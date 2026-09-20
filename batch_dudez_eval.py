import os
import sys
import logging
import time
import tempfile
import pandas as pd
from rdkit import Chem
from rdkit import RDLogger
RDLogger.DisableLog("rdApp.*")
#os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
import multiprocessing
if __name__ == '__main__':
    multiprocessing.set_start_method('spawn', force=True)

# ===================== 配置区 =====================
PLANET_ROOT = "C:/Users/44199/Downloads/PLANET-main"
DATASET_ROOT = "D:/dudez-smi/dudez-smi_fixed"
OUTPUT_DIR = os.path.join(PLANET_ROOT, "dudez_eval_output")
os.makedirs(OUTPUT_DIR, exist_ok=True)

targets = [
    "AA2AR", "ABL1", "ACES", "ADA", "ADRB2", "AMPC", "ANDR", "CSF1R", "CXCR4",
    "DEF", "DRD4", "EGFR", "FA7", "FA10", "FABP4", "FGFR1", "FKB1A", "GLCM",
    "HDAC8", "HIVPR", "HMDH", "HS90A", "ITAL", "KIT", "KITH", "LCK", "MAPK2",
    "MK01", "MT1", "NRAM", "PARP1", "PLK1", "PPARA", "PTN1", "PUR2", "RENI",
    "ROCK1", "SRC", "THRB", "TRY1", "TRYB1", "UROK", "XIAP"
]
#targets = ["FA7", "FA10", "THRB", "TRY1"]

LOG_FILE = os.path.join(PLANET_ROOT, "batch_dudez_run.log")
SUMMARY_CSV = os.path.join(OUTPUT_DIR, "summary_roc_results.csv")
# ==================================================

# 日志配置
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

# 将PLANET加入模块搜索路径，导入workflow
sys.path.insert(0, PLANET_ROOT)
from PLANET_run import workflow

def read_smi_with_label(smi_path, label):
    """读取smi，返回list[(smiles, name, label)]"""
    rows = []
    if not os.path.exists(smi_path):
        logger.error(f"SMI不存在 {smi_path}")
        return rows
    with open(smi_path, "r", encoding="utf‑8") as f:
        for idx,line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            smi = parts[0]
            name = parts[1] if len(parts)>=2 else f"{label}_{idx}"
            rows.append((smi, name, label))
    return rows


def run_single_target(target_name):
    logger.info(f"===== 开始靶点 {target_name} =====")
    t0 = time.time()

    rec_pdb = os.path.join(DATASET_ROOT, target_name, "rec.crg.pdb")
    xtal_lig_pdb = os.path.join(DATASET_ROOT, target_name, "xtal-lig.pdb")
    lig_smi_path = os.path.join(DATASET_ROOT, target_name, "dudez_0pt5LD_ligand_poses.smi")
    decoy_smi_path = os.path.join(DATASET_ROOT, target_name, "dudez_0pt5LD_decoy_poses.smi")

    for fp in [rec_pdb, xtal_lig_pdb, lig_smi_path, decoy_smi_path]:
        if not os.path.exists(fp):
            logger.error(f"[{target_name}]缺失文件 {fp}，跳过")
            return None

    # 读入活性+诱饵
    list_active = read_smi_with_label(lig_smi_path, "active")
    list_decoy = read_smi_with_label(decoy_smi_path, "decoy")
    all_mols = list_active + list_decoy
    logger.info(f"[{target_name}] active:{len(list_active)} decoy:{len(list_decoy)} total:{len(all_mols)}")

    # -------- 生成临时文件 --------
    tmp_dir = tempfile.TemporaryDirectory()
    tmpdir_path = tmp_dir.name
    tmp_merged_smi = os.path.join(tmpdir_path, "merged.smi")
    tmp_lig_sdf = os.path.join(tmpdir_path, "xtal_lig.sdf")

    # 1.写出合并smi文件，格式：smiles  name
    with open(tmp_merged_smi, "w", encoding="utf‑8") as fout:
        for smi,name,_ in all_mols:
            fout.write(f"{smi} {name}\n")

    # 2.xtal‑lig.pdb → 临时sdf，workflow需要ligand_sdf参数
    mol_lig = Chem.MolFromPDBFile(xtal_lig_pdb, removeHs=False)
    if mol_lig is None:
        logger.error(f"[{target_name}] xtal‑lig.pdb解析失败，跳过")
        tmp_dir.cleanup()
        return None
    w = Chem.SDWriter(tmp_lig_sdf)
    w.write(mol_lig)
    w.close()

    # --------调用PLANET workflow --------
    try:
        pred_affs, pred_names, pred_smis = workflow(
            protein_pdb=rec_pdb,
            mol_file=tmp_merged_smi,
            ligand_sdf=tmp_lig_sdf,
            centeriod_x=None,
            centeriod_y=None,
            centeriod_z=None
        )
    except Exception as e:
        logger.exception(f"[{target_name}] workflow执行异常")
        tmp_dir.cleanup()
        return None

    tmp_dir.cleanup() #清理全部临时文件

    # --------组装结果DataFrame --------
    df_out = pd.DataFrame()
    df_out["SMILES"] = pred_smis
    df_out["mol_name"] = pred_names
    df_out["PLANET_affinity"] = pred_affs

    # 把label合并进来；构建映射 name → label
    name2label = {name:lab for smi,name,lab in all_mols}
    df_out["label"] = df_out["mol_name"].map(name2label)

    target_csv = os.path.join(OUTPUT_DIR, f"{target_name}_result.csv")
    df_out.to_csv(target_csv, index=False)
    logger.info(f"[{target_name}] 打分结果保存 {target_csv}")

    # 计算AU‑ROC
    from sklearn.metrics import roc_auc_score
    valid = df_out["label"].notna()
    df_valid = df_out.loc[valid].copy()
    if len(df_valid) <2 or df_valid["label"].nunique()<2:
        logger.warning(f"[{target_name}]有效样本不足，无法计算AUROC")
        auroc = float("nan")
    else:
        y_true = (df_valid["label"]=="active").astype(int)
        y_score = df_valid["PLANET_affinity"]
        auroc = roc_auc_score(y_true, y_score)

    cost = time.time()-t0
    logger.info(f"[{target_name}] AUROC={auroc:.4f},耗时 {cost:.2f}s")
    return {
        "target":target_name,
        "auroc":auroc,
        "time_sec":cost,
        "n_active":len(list_active),
        "n_decoy":len(list_decoy),
        "valid_samples":len(df_valid)
    }


if __name__ == "__main__":
    logger.info("======== DUDEZ批量评估启动 ========")
    logger.info(f"PLANET_ROOT:{PLANET_ROOT}")
    logger.info(f"DATASET_ROOT:{DATASET_ROOT}")
    logger.info(f"靶点总数:{len(targets)}")
    summary = []
    for t in targets:
        res = run_single_target(t)
        if res is not None:
            summary.append(res)
    df_sum = pd.DataFrame(summary)
    df_sum.to_csv(SUMMARY_CSV, index=False)
    logger.info(f"汇总指标保存 {SUMMARY_CSV}")
    valid_auroc = df_sum["auroc"].dropna()
    if len(valid_auroc)>0:
        logger.info(f"有效靶点数量:{len(valid_auroc)} 平均AUROC: {valid_auroc.mean():.4f}")
    logger.info("========全部任务结束========")