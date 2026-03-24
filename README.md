# 照片/视频自动整理工具

自动扫描电脑所有磁盘中的**照片和视频**，根据 EXIF / 视频元数据区分**相机/手机**拍摄，按**设备型号 + 年-季度-月**整理到目标文件夹，并生成溯源报告。

### 组合使用

`--copy-all` 和 `--copy-unknown*` 可自由组合，互不干扰：

```bash

#优先：
python main.py --copy-all --copy-unknown --fix-time --write-exif --nsfw-copy --output-dir "H:\All_相册_20260311" --scan-dirs "H:\All_相册_20260311" #扫描，并且复制和移动文件，并且修复时间信息，填写拍摄日期，nsfw操作。未知设备复制图片和视频

# 不限设备 + 也复制未识别的照片（不含未识别视频）
python main.py --dry-run --copy-all --copy-unknown-photo --output-dir "H:\All_相册_20260307" --scan-dirs "H:\All_相册_20260307" #仅扫描，不复制和移动文件

python main.py --copy-all --copy-unknown --fix-time --output-dir "H:\All_相册_20260311" --scan-dirs "H:\All_相册_20260311" #扫描，并且复制和移动文件，并且修复时间信息，冻结nsfw操作。未知设备复制图片和视频

python main.py --copy-all --copy-unknown-photo --output-dir "H:\All_相册_20260307" --scan-dirs "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi" "H:\Backup\" "H:\All_相册_20260305\" "H:\All_相册_20260306\" "H:\相册源文件\"

python main.py --copy-all --copy-unknown-photo --output-dir "H:\All_相册_20260306" --scan-dirs "H:\All_相册_20260305\" "H:\Backup\" "H:\相册备份_20260301\" "H:\相册源文件\"


# 不限设备 + 复制全部未识别文件（照片+视频）= 复制一切
python main.py --copy-all --copy-unknown --scan-dirs "G:\相册_G" --output-dir "H:\All_相册"

# 只复制小米+苹果 + 同时复制未识别照片
python main.py --devices xiaomi,apple --copy-unknown-photo --scan-dirs "G:\相册_G" --output-dir "H:\All_相册"

# 禁用 NSFW 检测
python main.py --no-nsfw --copy-all --copy-unknown-photo --output-dir "H:\All_相册" --scan-dirs "G:\相册_G"
```

### 时间修复（fix_timestamps.py）

整理后的文件可能因跨盘复制导致 mtime/ctime 变为复制时间，使云盘排序错误。`fix_timestamps.py` 可扫描已整理目录，匹配真实拍摄时间并修正文件时间戳，同时校正年-季度目录归属。

**推荐工作流程：**

```bash
# 步骤 1：整理文件（默认不改时间）
python main.py --copy-all --copy-unknown-photo --output-dir "H:\All_相册_20260307" --scan-dirs "H:\All_相册_20260307"

# 步骤 2：DRY-RUN 扫描时间报告（默认，仅生成报告，不修改任何文件）
python fix_timestamps.py --scan-dir "H:\All_相册_20260307"

# 查看报告（自动保存在第一个扫描目录下）
#   - fix_timestamps_full_report.csv  完整扫描报告（所有文件）
#   - fix_timestamps_moves.csv        需要移动的文件清单

# 步骤 3：确认报告无误后，真正执行修改
python fix_timestamps.py --apply --scan-dir "H:\All_相册_20260307"
```

**一步到位（整理时直接修正时间）：**

```bash
python main.py --copy-all --copy-unknown-photo --fix-time --output-dir "H:\All_相册_20260307" --scan-dirs "H:\All_相册_20260307"
```

> 两边时间匹配逻辑完全一致（共享 `time_utils.py` 模块），结果保证相同。

**更多 fix_timestamps.py 用法：**

```bash
# 限制扫描数量（用于验证）
python fix_timestamps.py --scan-dir "H:\All_相册_20260307\All_1_目标设备_手机照片" --limit 100

# 同时写入缺失的 EXIF 拍摄时间（仅 JPEG）
python fix_timestamps.py --apply --write-exif --scan-dir "H:\All_相册_20260307\All_1_目标设备_手机照片"

# 指定移动报告导出路径
python fix_timestamps.py --scan-dir "H:\All_相册_20260307\All_1_目标设备_手机照片" --export-moves "D:\reports\moves.csv"
```

**时间匹配优先级：**

| 优先级 | 来源 | 说明 |
|---|---|---|
| 1 | EXIF DateTimeOriginal | 拍摄时间（最可信） |
| 2 | EXIF DateTimeDigitized | 数字化时间（拍摄时间缺失时可信） |
| 3 | 视频 creation_time | ffprobe 读取的视频创建时间 |
| 4 | 回退 min() | 取 EXIF DateTime、mtime、ctime、文件名日期中的最小合理值 |

已内置相机重置日期过滤（2000-01-01 等）和年份范围校验（1993 ~ 明天），避免虚假时间污染。

**修改的文件属性：** mtime（修改时间）+ Windows ctime（创建时间）→ 修正为真实拍摄时间；atime（访问时间）**不修改**。

**fix_timestamps.py CLI 参数：**

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--scan-dir` | （必填） | 扫描目录（空格分隔多个路径） |
| `--apply` | False | 真正执行修改（默认 DRY-RUN 仅报告） |
| `--write-exif` | False | 对 JPEG 写入缺失的 EXIF DateTimeOriginal |
| `--write-video-meta` | False | 对 MP4/MOV 用 ffmpeg 写入 creation_time（较慢） |
| `--limit` | 0 | 限制扫描文件数（0 = 全量） |
| `--export-moves` | 自动 | 自定义移动报告导出路径 |

### 高级选项

```bash
# 调整线程数（CPU 利用率低时可增大）
python main.py --workers 64

# 禁用目录排除规则，扫描一切（最彻底，包括系统目录）
python main.py --no-exclude --include-hidden

# 指定输出盘符
python main.py --dest-drive "F:\"

# 指定完整输出目录（已有目录则续写，不再自动生成时间戳文件夹）
python main.py --output-dir "H:\All_相册" --scan-dirs "G:\相册_G"

# 试运行（不实际复制，仅生成报告）
python main.py --dry-run --scan-dirs "G:\相册_G"

# NSFW 自定义阈值（默认 0.5）
python main.py --nsfw-threshold 0.6 --scan-dirs "G:\相册_G" --output-dir "H:\All_相册"

# 禁用 NSFW 检测（加速运行）
python main.py --no-nsfw --scan-dirs "G:\相册_G" --output-dir "H:\All_相册"
```

## 功能特性

- 全盘并行扫描（二级展开 + 多线程，默认 32 线程）
- 支持 **18 种图片格式** + **13 种视频格式**（MP4/MOV/MKV 等）
- 视频元数据读取：ffprobe 优先 → 内置 MP4/MOV 解析器回退 → 同目录照片推断兜底
- 智能设备分类：相机、手机、未识别
- **设备过滤**：默认只复制指定品牌，其余仅记录在报告中
- 已识别设备：按 **设备名/日期** 两级归档（如 `Canon EOS R5/2024-Q1-M1-2-3/`），照片视频同目录
- **营销名映射**：HUAWEI/Samsung/Xiaomi 等型号自动添加营销名（如 `HUAWEI P40 ANA-AN00`）
- **设备名合并**：自动统一相近设备名变体（如 MiOne/MI-ONE Plus → `Xiaomi Mi 1 MiOne`）
- 小图过滤：自动排除表情包/缩略图（<100KB 或 <300px）
- 文件去重（快速哈希：文件大小 + 首尾 64KB）
- 重复文件对比：报告中展示每个重复文件与原始文件的哈希对比
- **同盘复用**：复制前自动扫描目标盘已有文件，相同文件直接 rename（秒移），避免重复跨盘复制
- 三阶段并行处理（并行哈希 → 串行去重 → 同盘复用/并行复制）
- **NSFW 检测**（可选）：两阶段方案（Falconsai 粗筛 + NudeNet 精检），GPU 加速，疑似文件隔离到独立文件夹
- 报告备注：标注每个文件的设备信息来源（自识别 / 同目录推断 / 无法识别 / 无日期等）
- Ctrl+C 安全中断：第一次生成已完成部分报告，第二次强制退出
- 每个目标文件夹生成 `filelist.txt`，记录文件名 → 原始路径对齐映射
- 生成 HTML + CSV 双格式溯源报告（支持全局搜索 + 每列筛选）

## 目标文件夹结构

默认模式（仅复制目标设备）：
```
H:\All_相册\
  ├── All_1_手机照片\
  │   ├── Xiaomi 14 23127PN0CC\
  │   │   ├── 2024-Q1-M1-2-3\
  │   │   └── 2024-Q3-M7-8-9\
  │   └── Apple iPhone 15 Pro\
  │       └── 2024-Q3-M7-8-9\
  │           ├── IMG_0001.HEIC
  │           └── filelist.txt       ← 记录每个文件的原始路径
  ├── All_2_相机照片\
  │   └── Canon EOS R5\
  │       └── 2024-Q1-M1-2-3\
  ├── All_3_DJI_大疆\                ← DJI 设备专属目录
  │   ├── DJI_FLIP_FC8582\
  │   │   └── 2025-Q3-M7-8-9\
  │   │       ├── DJI_20250705.MP4
  │   │       └── DJI_20250705.SRT   ← 伴随文件随行复制
  │   └── DJI_OsmoAction5_Pro_AC004\
  │       └── 2025-Q3-M7-8-9\
  ├── All_4_未识别设备照片\          ← 需 --copy-unknown 才会有
  ├── 整理报告_xxx.html
  └── 整理报告_xxx.csv
```

`--copy-all` 模式（复制所有设备，自动区分目标/其他）：
```
H:\All_相册\
  ├── All_1_目标设备_手机照片\       ← 目标设备（如 Xiaomi、Apple…）
  │   ├── HUAWEI P40 ANA-AN00\      ← 自动添加营销名
  │   │   └── 2024-Q1-M1-2-3\
  │   └── Xiaomi 14 23127PN0CC\
  │       └── 2024-Q1-M1-2-3\
  ├── All_2_目标设备_相机照片\
  │   └── Canon EOS R5\
  │       └── 2024-Q1-M1-2-3\
  ├── All_3_DJI_大疆\                ← DJI 设备专属目录
  │   └── DJI_FLIP_FC8582\
  │       └── 2025-Q3-M7-8-9\
  ├── All_4_其他设备_手机照片\       ← 非目标设备
  │   └── OPPO Find X7\
  │       └── 2024-Q2-M4-5-6\
  ├── All_5_其他设备_相机照片\
  │   └── Nikon D750\               ← 简化 "NIKON CORPORATION NIKON D750"
  │       └── 2024-Q3-M7-8-9\
  ├── All_6_其他设备_未识别设备照片\  ← 未识别设备（按时间分文件夹）
  ├── All_7_文档图片\                ← 文档类图片（默认开启）
  │   ├── 截图\                      ← 截图文件归入此子目录
  │   │   └── {设备名}/{年-季度}/
  │   ├── All_1_目标设备_手机照片\    ← 模型检出的文档图片
  │   │   └── {设备名}/{年-季度}/
  │   └── ...
  ├── All_999_NSFW\                  ← 需 --nsfw 才会有
  ├── All_F_人物相册\                ← 需 --face 才会有
  ├── 整理报告_xxx.html
  └── 整理报告_xxx.csv
```

`filelist.txt` 示例（ASCII 表头 + `|` 分隔，严格对齐）：
```
# 文件列表 — 共 3 个文件
# 目标目录: H:\All_相册\All_2_目标设备_相机照片\Canon EOS R5\2024-Q1-M1-2-3
# 列: 文件名(Filename) | 拍摄时间(Date) | 大小(Size) | 设备(Device) | 参数(Params) | 镜头(Lens) | GPS(GPS) | 原始路径(Source)
#
Filename      | Date                | Size    | Device       | Params                   | Lens            | GPS           | Source
--------------+---------------------+---------+--------------+--------------------------+-----------------+---------------+---------
IMG_0001.CR3  | 2024-01-15 10:30:00 | 25.3MB  | Canon EOS R5 | ISO400 f/2.8 1/200s 50mm | RF 50mm F1.2 L  | 31.23, 121.47 | E:\相机\...
IMG_0002.JPG  | 2024-01-15 10:31:00 | 8.2MB   | Canon EOS R5 | ISO200 f/4.0 1/500s 70mm | RF 24-70mm F2.8 |               | E:\相机\...
MVI_0003.MP4  | 2024-01-15 10:32:00 | 156.7MB | Canon EOS R5 |                          |                 |               | E:\相机\...
```

## NSFW 检测

可选功能，通过 `--nsfw` 启用。采用两阶段检测方案，兼顾速度和准确性：

| 阶段 | 模型 | 原理 | 作用 |
|---|---|---|---|
| 粗筛 | Falconsai/nsfw_image_detection (ViT) | 整图二分类（normal/nsfw） | GPU batch 推理，快速排除正常文件（阈值 0.3） |
| 精检 | NudeNet (YOLOv8) | 目标检测，识别暴露身体部位 | 仅对粗筛嫌疑文件运行，消除误检（阈值 50%） |

精检识别的部位类别：`FEMALE_GENITALIA_EXPOSED`、`MALE_GENITALIA_EXPOSED`、`FEMALE_BREAST_EXPOSED`、`ANUS_EXPOSED`、`BUTTOCKS_EXPOSED`

检测特性：
- GPU (CUDA) 加速，batch 推理提升吞吐
- 视频自动抽帧检测（ffmpeg 提取关键帧）
- 检测结果缓存到目标盘根目录（`H:\.photo_organizer\nsfw_score_cache.json`），跨输出目录自动复用，断点续检
- 中文路径兼容（绕过 OpenCV imread 的 Unicode 限制）
- 检出文件隔离到 `All_999_NSFW` 目录
- 默认开启，依赖未安装时自动跳过；可用 `--no-nsfw` 手动关闭

## 文档图片检测

默认开启，通过 `--no-document` 禁用。使用 Mozilla/docornot 模型（DeiT-tiny, ONNX）区分文档类图片（证件、发票、书页、截图等）和自然照片。

| 属性 | 值 |
|---|---|
| 模型 | mozilla/docornot (DeiT-tiny, 5.5M 参数) |
| 推理格式 | ONNX (GPU/CPU 自动回退) |
| 输入 | 224×224, ImageNet 归一化 |
| 分类 | picture (0) / document (1) |
| 默认阈值 | 0.5 |

检测特性：
- 仅检测图片文件（视频不参与文档检测）
- 跳过 RAW 文件和已识别的截图（截图默认归入文档类）
- 跳过 DJI 文件
- GPU (CUDA) batch 推理 + CPU 预处理双缓冲流水线
- 检测结果缓存到 `H:\.photo_organizer\document_score_cache.json`，跨输出目录自动复用
- 检出的文档图片路由到 `All_7_文档图片/{原始分类相对路径}`，保留设备/时间目录结构

截图处理：
- 截图通过文件名关键词识别（Screenshot、截图、截屏等），直接归入 `All_7_文档图片/截图/`
- 截图不再经过模型检测，减少不必要的计算

路由优先级（从低到高）：截图 → 文档 → DJI → NSFW（最高，覆盖所有）

### 首次使用

```bash
# 1. 安装依赖
pip install optimum[onnxruntime] transformers

# 2. 导出 ONNX 模型（仅需一次，约 22MB）
python _export_docornot_onnx.py

# 3. 运行（文档检测默认开启）
python main.py --copy-all --scan-dirs "G:\相册_G"

# 禁用文档检测
python main.py --no-document --copy-all --scan-dirs "G:\相册_G"

# 调整阈值
python main.py --document-threshold 0.7 --copy-all --scan-dirs "G:\相册_G"
```

## 人脸识别聚类（--face）

可选功能，通过 `--face` 启用。在文件复制完成后（Phase 4），对目标盘图片执行人脸检测、嵌入提取和密度聚类，按人物创建 NTFS 硬链接文件夹 `All_F_人物相册`，**零额外磁盘空间**。

### 技术方案

| 阶段 | 技术 | 说明 |
|---|---|---|
| 人脸检测+嵌入 | InsightFace buffalo_l (ONNX) | 512-D ArcFace 嵌入，GPU/CPU 自动回退 |
| 聚类 | HDBSCAN | 密度聚类，自动确定人物数量，无需预设 K 值 |
| 相册创建 | NTFS 硬链接 | 同一文件多个入口，不占额外磁盘空间 |

### 输出目录

```
All_相册_xxx/
├── All_F_人物相册/
│   ├── 人物_001/
│   │   ├── IMG_001.jpg    → 硬链接到 All_1_.../IMG_001.jpg
│   │   └── IMG_002.jpg    → 硬链接到 All_2_.../IMG_002.jpg
│   ├── 人物_002/
│   │   └── ...
│   └── face_index.json    ← 元数据索引
```

### 分阶段缓存

缓存存放在盘符根目录 `H:\.photo_organizer\`，不依赖文件路径，输出目录改名后仍可命中：

- **Stage 1**: `face_embedding_cache.json` — 人脸嵌入向量（最耗时，优先缓存）
- **Stage 2**: `face_clustering_cache.json` — 聚类结果（输入集合不变时直接复用）

### 使用方法

```bash
# 整理 + 人脸识别（完整流程）
python main.py --face --copy-all --scan-dirs "H:\相册源文件\"

# 仅缓存嵌入，不聚类不创建相册（预热缓存用）
python main.py --face --face-cache-only --copy-all --scan-dirs "H:\相册源文件\"

# 调整聚类最小样本数（默认 2，增大可减少小簇）
python main.py --face --face-min-cluster 3 --copy-all --scan-dirs "H:\相册源文件\"
```

### 额外依赖

```bash
pip install insightface onnxruntime-gpu scikit-learn opencv-python-headless
```

## 安装

```bash
pip install -r requirements.txt
```

首次运行若系统无 ffmpeg，会自动通过 `static-ffmpeg` 下载 ffprobe 二进制（约 70MB，一次性缓存）。

NSFW 检测额外依赖（默认开启，未安装则自动跳过）：
```bash
pip install onnxruntime-gpu nudenet opencv-python-headless
```

## 使用

### 基础用法

```bash
# 默认扫描所有磁盘，只复制默认目标设备的文件
python main.py

# 指定扫描目录
python main.py --scan-dirs "G:\相册_G"

# 同时扫描多个目录（空格分隔，每个路径用双引号包裹）
python main.py --scan-dirs "E:\相册_E" "F:\相册_F"

# 试运行（不实际复制，仅生成报告预览效果）
python main.py --scan-dirs "G:\相册_G" --dry-run
```

### 设备过滤控制

`--copy-all` 跳过品牌过滤，复制所有已识别设备（相机+手机），但**不影响**未识别文件的控制。

```bash
# 不限制目标设备品牌，复制所有已识别设备的文件
python main.py --copy-all --scan-dirs "G:\相册_G"

# 自定义目标设备品牌（逗号分隔，不区分大小写）
python main.py --devices xiaomi,apple,canon,nikon,sony --scan-dirs "G:\相册_G"
```

### 未识别文件控制

默认情况下，无 EXIF 或未识别设备的文件仅记录在报告中，不复制。可通过以下参数独立控制：

```bash
# 仅复制未识别的照片（不含视频）
python main.py --copy-unknown-photo --scan-dirs "G:\相册_G"

# 仅复制未识别的视频（不含照片）
python main.py --copy-unknown-video --scan-dirs "G:\相册_G"

# 同时复制所有未识别的照片和视频
python main.py --copy-unknown --scan-dirs "G:\相册_G"
```

## CLI 参数一览

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--scan-dirs` | 所有磁盘 | 自定义扫描目录（空格分隔多个路径） |
| `--dest-drive` | `H:\` | 输出根盘符 |
| `--output-dir` | 自动生成 | 指定完整输出目录路径 |
| `--workers` | 32 | 并行线程数 |
| `--devices` | xiaomi,redmi,apple,huawei,honor,samsung,dji | 目标设备品牌（逗号分隔） |
| `--copy-all` | False | 跳过品牌过滤，复制所有已识别设备的文件 |
| `--copy-unknown` | False | 复制全部未识别文件（照片+视频） |
| `--copy-unknown-photo` | False | 仅复制未识别的照片 |
| `--copy-unknown-video` | False | 仅复制未识别的视频 |
| `--nsfw` / `--no-nsfw` | True | NSFW 两阶段检测（默认开启，依赖缺失自动跳过；`--no-nsfw` 关闭） |
| `--nsfw-threshold` | 0.5 | NudeNet 精检最终阈值（0.0~1.0） |
| `--document` / `--no-document` | True | 文档图片检测（默认开启，模型缺失自动跳过；`--no-document` 关闭） |
| `--document-threshold` | 0.5 | 文档图片检测阈值（0.0~1.0） |
| `--face` / `--no-face` | False | 人脸识别聚类（默认关闭；`--face` 开启） |
| `--face-min-cluster` | 2 | 人脸聚类最小样本数（至少出现 N 张照片才建人物文件夹） |
| `--face-cache-only` | False | 仅检测+缓存嵌入，不聚类不创建相册 |
| `--fix-time` | False | 复制后修正文件时间戳为真实拍摄时间（默认关闭，可单独用 `fix_timestamps.py`） |
| `--no-exclude` | False | 禁用目录排除规则 |
| `--include-hidden` | False | 扫描隐藏目录 |
| `--dry-run` | False | 试运行，不实际复制 |
| `--verbose` / `-v` | False | 显示详细日志 |

> **组合逻辑**：`--copy-all` 控制已识别设备（相机/手机）的品牌过滤，`--copy-unknown*` 控制未识别文件。NSFW 检测和文档检测默认开启，缓存存放在目标盘根目录（如 `H:\.photo_organizer\`），不同输出目录自动共享。

## DJI 大疆设备处理

DJI 设备的照片和视频统一归入 `All_3_DJI_大疆` 专属目录，不受目标设备/其他设备的分类过滤影响。

### 设备识别

| 识别方式 | 数据来源 | 示例 | 合并设备名 |
|---|---|---|---|
| EXIF Make/Model | 照片/视频的 make 含 "DJI" | DJI FC8582 | DJI_FLIP_FC8582 |
| Writing application | 视频元数据的 encoder 字段 | DJI FLIP | DJI_FLIP_FC8582 |
| Writing application | 视频元数据的 encoder 字段 | DJI OsmoAction5 Pro | DJI_OsmoAction5_Pro_AC004 |
| 同文件夹推断 | 同目录下有已识别的 DJI 文件 | （无 EXIF 的文件） | 继承同目录 DJI 设备标签 |

### 伴随文件随行

DJI 视频/照片的同名非媒体文件（如 `.SRT` 字幕、`.LRF` 低分辨率预览等）会自动随主文件一起复制到相同目标目录。

### 设备名映射配置

在 `config.py` 中维护 `DJI_MODEL_NAMES`（EXIF model → 设备名）和 `DJI_APP_NAMES`（Writing application → 设备名），新增 DJI 设备时只需添加映射条目。

## 视频元数据识别流程

1. **ffprobe 读取**：优先从视频文件自身提取 make/model/creation_time
2. **compatible_brands 推断**：ffprobe 未返回品牌时，从 MP4 兼容品牌标记推断（如 Canon → CAEP）
3. **内置 MP4 解析器**：ffprobe 失败时，用纯 Python 解析 MP4/MOV 的 `udta` box
4. **同目录照片推断**：以上均无品牌信息时，从同目录照片的 EXIF 多数投票推断

## 源文件清理（cleanup_source.py）

整理完成后，可使用 `cleanup_source.py` 删除源盘中已确认复制到目标目录的重复文件，释放源盘空间。

### 工作原理

1. 读取指定目标目录下所有 `filelist.txt` 中的溯源记录（目标文件 ← 源文件路径）
2. 逐一验证：**文件大小比对 + 内容哈希比对**（xxhash，首尾 16KB 采样），确保源文件与目标文件完全一致
3. 验证通过后删除源文件（dry-run 模式仅生成报告，不实际删除）
4. 在每个源目录下生成 `_cleanup_log_{timestamp}.txt` 日志文件

### 删除日志格式

每个涉及的源目录都会生成独立的日志文件，格式如下：

```
# 源文件清理日志 - 试运行(dry-run)
# 生成时间: 2026-03-02 00:05:07
# 源目录: S:\media_3t\相册_rpi\手机相册\...\相机胶卷
# 记录数: 2
#
# 格式: 状态 | 源文件 | 大小 | 目标文件
#--------------------------------------------------------------------------------
可删除(dry-run) | S:\...\IMG_4293.JPG | 3.9MB | H:\...\Apple iPhone 8\2019-Q2-M4-5-6\IMG_4293.JPG
可删除(dry-run) | S:\...\IMG_4294.JPG | 3.2MB | H:\...\Apple iPhone 8\2019-Q2-M4-5-6\IMG_4294.JPG
#--------------------------------------------------------------------------------
# 小计: 可删除 2 个文件, 释放 7.1MB
```

状态字段含义：
- `可删除(dry-run)`：验证通过，dry-run 模式未实际删除
- `已删除`：验证通过并已删除
- `源文件不存在`：源路径指向的文件已不存在（可能已被手动删除）
- `目标文件不存在`：目标文件缺失，跳过
- `大小不匹配` / `哈希不匹配`：源文件与目标文件内容不一致，跳过（不删除）

### 使用方法


# dry-run 预览
python cleanup_source.py --target-dir "H:\All_相册_20260307" --source-dirs "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi"


python cleanup_source.py --target-dir "H:\All_相册_20260307\All_1_目标设备_手机照片\Xiaomi 14 23127PN0CC\2025-Q1-M1-2-3" --source-dirs "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi"

python cleanup_source.py --target-dir "H:\All_相册_20260307\All_1_目标设备_手机照片\Xiaomi 14 23127PN0CC\2025-Q1-M1-2-3" --source-dirs "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi"

# 确认后真正删除
python cleanup_source.py --execute --target-dir "H:\All_相册_20260307" --source-dirs "E:\相册_E" "G:\相册_G"


```bash
# dry-run（默认，只生成报告不删除）— 先用这个确认
python cleanup_source.py "G:\相册_G"

# 多个目录同时处理
python cleanup_source.py "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi"

# 确认 dry-run 报告无误后，真正执行删除
python cleanup_source.py --execute "E:\相册_E" "F:\相册_F" "G:\相册_G" "I:\相册_I" "S:\media_3t\相册_rpi"
```

### CLI 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `target_dirs` | （必填） | 一个或多个目标目录路径（已整理好的、包含 filelist.txt 的文件夹） |
| `--execute` | False | 真正执行删除（默认为 dry-run 模式） |
| `--workers` | 8 | 并行线程数 |

### 安全机制

- **默认 dry-run**：不加 `--execute` 绝不删除任何文件
- **哈希验证**：删除前必须通过大小 + 内容哈希双重校验
- **日志可追溯**：每个源目录独立生成带时间戳的日志文件
- **源目录不可写时 fallback**：日志自动写入目标目录

## 安全说明

- **源文件只读**（整理阶段）：`main.py` 不修改/删除原始文件（扫描和复制均只读）
- **时间修改默认关闭**：`main.py` 默认不修改文件时间戳，需显式 `--fix-time` 或单独运行 `fix_timestamps.py --apply`
- **源文件清理**（清理阶段）：`cleanup_source.py` 需显式 `--execute` 才会删除，且删除前逐文件哈希验证
- **同盘复用**：目标盘上已有的相同文件会被移动到新位置（不跨盘复制），原位置文件消失
- 支持中断后重新运行（已复制的文件自动跳过）
- Ctrl+C 第一次安全中断并生成部分报告，第二次强制退出
