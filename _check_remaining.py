"""检查 MiOne 残留在 All_7 的 4 个文件"""
import sys, io, os
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
from doc_detector import DocumentDetector

det = DocumentDetector()
DIR = r"H:\All_相册_20260311\All_7_文档图片\All_1_目标设备_手机照片\Xiaomi Mi 1 MiOne\2014-Q2-M4-5-6"
for fn in sorted(os.listdir(DIR)):
    if fn == "filelist.txt":
        continue
    fp = os.path.join(DIR, fn)
    r = det.predict_detail(fp)
    probs = r["doctype_probs"]
    p_doc = probs.get("document_handwritten", 0) + probs.get("document_printed", 0)
    sa = r["score_a"]
    fuse = r["ensemble"]
    top3 = sorted(probs.items(), key=lambda x: -x[1])[:3]
    print(f"{fn}: A={sa:.4f} P(doc)={p_doc:.4f} fuse={fuse:.4f}")
    for c, p in top3:
        print(f"   {c}: {p:.4f}")
