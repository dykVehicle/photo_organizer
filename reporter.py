"""报告生成模块：HTML + CSV 双格式溯源报告（支持视频+设备过滤统计）"""

import csv
import json
import logging
import os
from collections import Counter, defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Set

from jinja2 import Environment

import config
from organizer import CopyRecord, OrganizeResult

logger = logging.getLogger(__name__)


def _safe_json_for_script(obj) -> str:
    """将对象序列化为可安全嵌入 <script> 标签的 JSON，转义 </、<>、& 及行分隔符防止 XSS/标签闭合。"""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>照片/视频整理报告 - {{ timestamp }}</title>
<style>
  *{margin:0;padding:0;box-sizing:border-box}
  body{font-family:"Microsoft YaHei","Segoe UI",sans-serif;background:#f0f2f5;color:#333;padding:0}
  .top-nav{position:sticky;top:0;z-index:100;background:#1a1a2e;color:#fff;padding:10px 20px;display:flex;align-items:center;gap:18px;font-size:14px;box-shadow:0 2px 8px rgba(0,0,0,.2)}
  .top-nav .title{font-size:18px;font-weight:700;margin-right:auto}
  .top-nav a{color:#dfe6e9;text-decoration:none;padding:4px 10px;border-radius:6px;transition:.2s}
  .top-nav a:hover{background:rgba(255,255,255,.15);color:#fff}
  .container{max-width:1400px;margin:0 auto;padding:20px}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:24px}
  .card{background:#fff;border-radius:10px;padding:14px;text-align:center;box-shadow:0 2px 6px rgba(0,0,0,.05)}
  .card .num{font-size:28px;font-weight:700}
  .card .label{font-size:11px;color:#888;margin-top:2px}
  .card.camera .num{color:#e17055}.card.phone .num{color:#0984e3}.card.unknown .num{color:#636e72}
  .card.dup .num{color:#fdcb6e}.card.err .num{color:#d63031}.card.total .num{color:#00b894}
  .card.skip .num{color:#a29bfe}.card.nodev .num{color:#b2bec3}
  .card.photo .num{color:#e17055}.card.video .num{color:#6c5ce7}
  section{background:#fff;border-radius:10px;padding:20px;margin-bottom:20px;box-shadow:0 2px 6px rgba(0,0,0,.05)}
  section h2{font-size:17px;color:#2d3436;margin-bottom:14px;border-left:4px solid #0984e3;padding-left:10px}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th{background:#f8f9fa;padding:8px 6px;text-align:left;font-weight:600;color:#555;border-bottom:2px solid #dee2e6}
  td{padding:6px;border-bottom:1px solid #eee;word-break:break-all}
  tr:hover td{background:#f8f9fa}
  .status-ok{color:#00b894}.status-dup{color:#fdcb6e}.status-skip{color:#a29bfe}.status-nodev{color:#b2bec3}.status-err{color:#d63031}
  .badge{display:inline-block;padding:2px 6px;border-radius:8px;font-size:10px;color:#fff}
  .badge-camera{background:#e17055}.badge-phone{background:#0984e3}.badge-unknown{background:#636e72}
  .target-yes{font-weight:700;color:#00b894}.target-no{color:#b2bec3}
  .media-video{color:#6c5ce7;font-weight:600}.media-photo{color:#636e72}
  #detailTbl{table-layout:fixed}
  #detailTbl th,#detailTbl td{overflow:hidden;text-overflow:ellipsis}
  .detail-wrap{max-height:80vh;overflow:auto;border:1px solid #dee2e6;border-radius:8px}
  #detailTbl thead tr:first-child th{position:sticky;top:0;z-index:12;background:#f8f9fa;box-shadow:0 1px 0 #dee2e6}
  #detailTbl thead tr.col-filter td{position:sticky;top:30px;z-index:11;background:#fff;border-bottom:2px solid #dee2e6;padding:4px 3px}
  .col-filter input{width:100%;padding:3px 5px;border:1px solid #dee2e6;border-radius:4px;font-size:11px;box-sizing:border-box}
  .match-info{font-size:12px;color:#888;margin:8px 0}
</style>
</head>
<body>
<nav class="top-nav">
  <span class="title">照片/视频整理报告</span>
  <a href="#sec-summary">概览</a>
  <a href="#sec-folders">来源文件夹</a>
  <a href="#sec-devices">设备统计</a>
  <a href="#sec-dups">重复文件</a>
  <a href="#sec-detail">详细溯源</a>
</nav>
<div class="container">
  <p style="text-align:center;color:#666;font-size:13px;margin:12px 0">{{ timestamp }} | 目标设备: {{ target_devices_display }}</p>

  <div id="sec-summary" class="cards">
    <div class="card total"><div class="num">{{ total }}</div><div class="label">发现总数</div></div>
    <div class="card photo"><div class="num">{{ photo_count }}</div><div class="label">照片</div></div>
    <div class="card video"><div class="num">{{ video_count }}</div><div class="label">视频</div></div>
    <div class="card camera"><div class="num">{{ camera_count }}</div><div class="label">相机</div></div>
    <div class="card phone"><div class="num">{{ phone_count }}</div><div class="label">手机</div></div>
    <div class="card unknown"><div class="num">{{ unknown_count }}</div><div class="label">未识别</div></div>
    <div class="card total"><div class="num">{{ copied }}</div><div class="label">成功复制</div></div>
    <div class="card dup"><div class="num">{{ dup_count }}</div><div class="label">重复跳过</div></div>
    <div class="card skip"><div class="num">{{ not_target_count }}</div><div class="label">非目标跳过</div></div>
    <div class="card nodev"><div class="num">{{ no_device_count }}</div><div class="label">无设备信息</div></div>
    <div class="card dup"><div class="num">{{ filtered_count }}</div><div class="label">小图过滤</div></div>
    <div class="card err"><div class="num">{{ error_count }}</div><div class="label">错误</div></div>
  </div>

  <section id="sec-folders">
    <h2>来源文件夹汇总（按文件数排序）</h2>
    <table>
      <tr><th>#</th><th>来源文件夹</th><th>总数</th><th>相机</th><th>手机</th><th>未识别</th><th>已复制</th><th>重复</th><th>非目标</th><th>过滤</th></tr>
      {% for f in source_folders %}
      <tr><td>{{ loop.index }}</td><td>{{ f.path }}</td><td><b>{{ f.total }}</b></td>
        <td>{{ f.camera or "-" }}</td><td>{{ f.phone or "-" }}</td><td>{{ f.unknown or "-" }}</td>
        <td class="status-ok">{{ f.copied or "-" }}</td><td>{{ f.dup or "-" }}</td><td>{{ f.not_target or "-" }}</td><td>{{ f.filtered or "-" }}</td></tr>
      {% endfor %}
    </table>
  </section>

  <section id="sec-devices">
    <h2>设备统计</h2>
    <table>
      <tr><th>品牌</th><th>型号</th><th>类型</th><th>数量</th><th>照片</th><th>视频</th><th>目标</th></tr>
      {% for item in device_stats %}
      <tr><td>{{ item.make or "未知" }}</td><td>{{ item.model or "未知" }}</td>
        <td><span class="badge badge-{{ item.dtype }}">{{ item.dtype_label }}</span></td>
        <td>{{ item.count }}</td><td>{{ item.photos }}</td><td>{{ item.videos }}</td>
        <td class="{{ 'target-yes' if item.is_target else 'target-no' }}">{{ "✓" if item.is_target else "—" }}</td></tr>
      {% endfor %}
    </table>
  </section>

  {% if dup_records %}
  <section id="sec-dups">
    <h2>重复文件对比（{{ dup_records|length }} 组）</h2>
    <p style="color:#888;font-size:12px;margin-bottom:10px">以下文件因哈希相同被跳过，列出重复文件与保留的原始文件</p>
    <table>
      <tr><th>#</th><th>重复文件（已跳过）</th><th>原始文件（已保留）</th><th>哈希</th><th>大小</th></tr>
      {% for d in dup_records %}
      <tr><td>{{ loop.index }}</td><td>{{ d.source }}</td><td>{{ d.dup_of }}</td>
        <td style="font-family:monospace;font-size:11px">{{ d.file_hash }}</td><td>{{ d.size_display }}</td></tr>
      {% endfor %}
    </table>
  </section>
  {% endif %}

  <section id="sec-detail">
    <h2>详细溯源表（共 {{ records|length }} 条）</h2>
    <p class="match-info" id="matchInfo"></p>
    <div class="detail-wrap">
    <table id="detailTbl">
      <thead>
        <tr><th style="width:40px">#</th><th style="width:25%">原始路径</th><th style="width:20%">目标路径</th><th style="width:50px">类型</th><th style="width:40px">媒体</th><th style="width:12%">品牌/型号</th><th style="width:80px">日期</th><th style="width:55px">大小</th><th style="width:60px">状态</th><th>备注</th></tr>
        <tr class="col-filter">
          <td></td>
          <td><input data-col="1" list="dl1" placeholder="原始路径" oninput="doFilter()"></td>
          <td><input data-col="2" list="dl2" placeholder="目标路径" oninput="doFilter()"></td>
          <td><input data-col="3" list="dl3" placeholder="类型" oninput="doFilter()"></td>
          <td><input data-col="4" list="dl4" placeholder="媒体" oninput="doFilter()"></td>
          <td><input data-col="5" list="dl5" placeholder="品牌/型号" oninput="doFilter()"></td>
          <td><input data-col="6" list="dl6" placeholder="日期" oninput="doFilter()"></td>
          <td><input data-col="7" list="dl7" placeholder="大小" oninput="doFilter()"></td>
          <td><input data-col="8" list="dl8" placeholder="状态" oninput="doFilter()"></td>
          <td><input data-col="9" list="dl9" placeholder="备注" oninput="doFilter()"></td>
        </tr>
      </thead>
      <tbody id="dtBody"></tbody>
    </table>
    </div>
    <div id="pagerBar" style="display:flex;align-items:center;gap:12px;margin-top:10px;font-size:.85rem;color:var(--muted);">
      <button type="button" id="btnPrev" onclick="goPage(-1)">上一页</button>
      <span id="pageInfo">第 1 / 1 页</span>
      <button type="button" id="btnNext" onclick="goPage(1)">下一页</button>
      <label>每页
        <select id="pageSizeSel" onchange="changePageSize()">
          <option value="100">100</option>
          <option value="200" selected>200</option>
          <option value="500">500</option>
        </select> 条
      </label>
    </div>
  </section>
</div>

<script>
var DATA={{ records_json | safe }};
var PAGE_SIZE=200;
var curPage=1;
var filteredIdx=[];
var MEDIA_MAP={video:'视频',photo:'照片',companion:'伴随文件'};

function _rowCols(r){
  return [
    '',
    r[1]||'',
    r[2]||'-',
    r[3]||'',
    MEDIA_MAP[r[4]]||r[4]||'照片',
    r[5]||'',
    r[6]||'-',
    r[7]||'',
    r[9]||'',
    r[10]||''
  ];
}

function _mkTd(text, cls){
  var td=document.createElement('td');
  if(cls)td.className=cls;
  td.textContent=text;
  return td;
}

function renderPage(){
  var tbody=document.getElementById('dtBody');
  while(tbody.firstChild)tbody.removeChild(tbody.firstChild);
  var totalMatched=filteredIdx.length;
  var totalPages=Math.max(1,Math.ceil(totalMatched/PAGE_SIZE));
  if(curPage>totalPages)curPage=totalPages;
  if(curPage<1)curPage=1;
  var start=(curPage-1)*PAGE_SIZE;
  var end=Math.min(start+PAGE_SIZE,totalMatched);
  var frag=document.createDocumentFragment();
  for(var k=start;k<end;k++){
    var idx=filteredIdx[k];
    var r=DATA[idx];
    var d=_rowCols(r);
    var tr=document.createElement('tr');
    tr.appendChild(_mkTd(String(idx+1)));
    tr.appendChild(_mkTd(d[1]));
    tr.appendChild(_mkTd(d[2]));
    var tdType=document.createElement('td');
    var sp=document.createElement('span');
    sp.className='badge badge-'+(r[3]||'unknown');
    sp.textContent=d[3];
    tdType.appendChild(sp);
    tr.appendChild(tdType);
    tr.appendChild(_mkTd(d[4], r[4]==='video'?'media-video':'media-photo'));
    tr.appendChild(_mkTd(d[5]));
    tr.appendChild(_mkTd(d[6]));
    tr.appendChild(_mkTd(d[7]));
    tr.appendChild(_mkTd(d[8], 'status-'+(r[8]||'')));
    tr.appendChild(_mkTd(d[9]));
    frag.appendChild(tr);
  }
  tbody.appendChild(frag);
  document.getElementById('matchInfo').textContent='匹配 '+totalMatched+' / '+DATA.length+' 条 (当前页 '+(totalMatched?start+1:0)+'-'+end+')';
  document.getElementById('pageInfo').textContent='第 '+curPage+' / '+totalPages+' 页';
  document.getElementById('btnPrev').disabled=(curPage<=1);
  document.getElementById('btnNext').disabled=(curPage>=totalPages);
}

function goPage(delta){
  curPage+=delta;
  renderPage();
}

function changePageSize(){
  PAGE_SIZE=parseInt(document.getElementById('pageSizeSel').value,10)||200;
  curPage=1;
  renderPage();
}

(function initTable(){
  filteredIdx=new Array(DATA.length);
  for(var i=0;i<DATA.length;i++)filteredIdx[i]=i;
  renderPage();
})();

var _timer=null;
function doFilter(){
  if(_timer)clearTimeout(_timer);
  _timer=setTimeout(_applyFilter,200);
}
function _applyFilter(){
  var inputs=document.querySelectorAll('.col-filter input');
  var filters=[];
  inputs.forEach(function(inp){
    var v=inp.value.trim().toLowerCase();
    if(v)filters.push({col:parseInt(inp.dataset.col,10),val:v});
  });
  filteredIdx=[];
  for(var i=0;i<DATA.length;i++){
    var d=_rowCols(DATA[i]);
    var vis=true;
    for(var j=0;j<filters.length;j++){
      var f=filters[j];
      if(String(d[f.col]).toLowerCase().indexOf(f.val)<0){vis=false;break;}
    }
    if(vis)filteredIdx.push(i);
  }
  curPage=1;
  renderPage();
}
</script>
</body>
</html>"""

STATUS_LABELS = {
    "ok": ("ok", "已复制"),
    "skipped_dup": ("dup", "重复跳过"),
    "skipped_exists": ("dup", "已存在"),
    "skipped_filtered": ("dup", "小图过滤"),
    "skipped_not_target": ("skip", "非目标设备"),
    "skipped_no_device": ("nodev", "无设备信息"),
    "dry_run": ("ok", "试运行"),
    "error": ("err", "错误"),
}

DTYPE_LABELS = {
    "camera": "相机",
    "phone": "手机",
    "unknown": "未识别",
    "dji_companion": "伴随文件",
}

MEDIA_LABELS = {
    "photo": "照片",
    "video": "视频",
    "companion": "伴随文件",
}


def _human_size(size_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size_bytes) < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def _record_to_js_array(r: CopyRecord) -> list:
    """将 CopyRecord 转为 JS 数组 [idx, source, dest, dtype, media, make_model, date, size, status_cls, status_lbl, note]"""
    status_class, status_label = STATUS_LABELS.get(r.status, ("err", r.status))
    make_model = r.make + (" / " + r.model if r.model else "")
    note = ""
    if r.dup_of:
        note = "重复: " + r.dup_of
    elif r.error_msg:
        note = r.error_msg
    return [
        0,  # placeholder for idx
        r.source,
        r.destination or "",
        r.device_type,
        r.media_type,
        make_model,
        r.date_taken or "",
        _human_size(r.file_size),
        status_class,
        status_label,
        note,
    ]


def _is_target_make(make: str, target_devices: Optional[Set[str]]) -> bool:
    if not target_devices or not make:
        return False
    make_lower = make.lower().strip()
    for kw in target_devices:
        if kw in make_lower:
            return True
    return False


def generate_report(
    result: OrganizeResult,
    report_dir: str,
    target_devices: Optional[Set[str]] = None,
    scan_dirs: Optional[List[str]] = None,
):
    """生成 HTML 和 CSV 报告。"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    timestamp_display = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    os.makedirs(report_dir, exist_ok=True)
    html_path = os.path.join(report_dir, f"整理报告_{timestamp}.html")
    csv_path = os.path.join(report_dir, f"整理报告_{timestamp}.csv")

    # ── 统计数据 ──
    type_counter = Counter(r.device_type for r in result.records)
    status_counter = Counter(r.status for r in result.records)
    media_counter = Counter(r.media_type for r in result.records)

    # 设备统计（含照片/视频分类和目标设备标记）
    device_detail: dict = {}
    for r in result.records:
        key = (r.make, r.model, r.device_type)
        if key not in device_detail:
            device_detail[key] = {"count": 0, "photos": 0, "videos": 0}
        device_detail[key]["count"] += 1
        if r.media_type == "video":
            device_detail[key]["videos"] += 1
        else:
            device_detail[key]["photos"] += 1

    device_stats = []
    for (make, model, dtype), d in sorted(device_detail.items(), key=lambda x: -x[1]["count"]):
        device_stats.append({
            "make": make,
            "model": model,
            "dtype": dtype,
            "dtype_label": DTYPE_LABELS.get(dtype, "未识别"),
            "count": d["count"],
            "photos": d["photos"],
            "videos": d["videos"],
            "is_target": _is_target_make(make, target_devices),
        })

    # 来源文件夹统计
    folder_data = defaultdict(lambda: {
        "total": 0, "camera": 0, "phone": 0, "unknown": 0,
        "copied": 0, "dup": 0, "filtered": 0, "not_target": 0,
    })
    for r in result.records:
        folder = os.path.dirname(r.source)
        d = folder_data[folder]
        d["total"] += 1
        dtype = r.device_type
        if dtype == "camera":
            d["camera"] += 1
        elif dtype == "phone":
            d["phone"] += 1
        else:
            d["unknown"] += 1
        if r.status in ("ok", "dry_run"):
            d["copied"] += 1
        elif r.status == "skipped_dup":
            d["dup"] += 1
        elif r.status == "skipped_filtered":
            d["filtered"] += 1
        elif r.status in ("skipped_not_target", "skipped_no_device"):
            d["not_target"] += 1

    source_folders = []
    for path, d in sorted(folder_data.items(), key=lambda x: -x[1]["total"]):
        source_folders.append({"path": path, **d})

    target_display = ", ".join(sorted(target_devices)) if target_devices else "全部"

    # ── 详情表 JS 数据（分页渲染，避免大 DOM） ──
    records_js = [_record_to_js_array(r) for r in result.records]

    # ── 重复文件对比列表 ──
    dup_records = []
    for r in result.records:
        if r.status == "skipped_dup" and r.dup_of:
            dup_records.append({
                "source": r.source,
                "dup_of": r.dup_of,
                "file_hash": r.file_hash[:16] + "..." if r.file_hash else "-",
                "size_display": _human_size(r.file_size),
            })

    # ── 生成 HTML（强制开启 autoescape=True，JSON 安全转义） ──
    env = Environment(autoescape=True)
    template = env.from_string(HTML_TEMPLATE)
    html_content = template.render(
        timestamp=timestamp_display,
        target_devices_display=target_display,
        total=len(result.records),
        photo_count=media_counter.get("photo", 0),
        video_count=media_counter.get("video", 0),
        camera_count=type_counter.get("camera", 0),
        phone_count=type_counter.get("phone", 0),
        unknown_count=type_counter.get("unknown", 0),
        copied=status_counter.get("ok", 0) + status_counter.get("dry_run", 0),
        dup_count=status_counter.get("skipped_dup", 0) + status_counter.get("skipped_exists", 0),
        not_target_count=status_counter.get("skipped_not_target", 0),
        no_device_count=status_counter.get("skipped_no_device", 0),
        filtered_count=status_counter.get("skipped_filtered", 0),
        error_count=status_counter.get("error", 0),
        device_stats=device_stats,
        source_folders=source_folders,
        dup_records=dup_records,
        records_json=_safe_json_for_script(records_js),
        records=result.records,
    )

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    logger.info("HTML 报告已生成: %s", html_path)

    # ── 生成 CSV ──
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "序号", "原始路径", "目标路径", "设备类型", "媒体类型",
            "设备品牌", "设备型号", "拍摄日期", "文件大小(字节)",
            "有EXIF日期", "状态", "哈希", "重复原始文件", "错误信息",
            "元数据写入", "文档分数", "NSFW分数", "路由原因",
            "文档缓存命中", "NSFW缓存命中",
        ])
        for i, r in enumerate(result.records, 1):
            writer.writerow([
                i, r.source, r.destination, DTYPE_LABELS.get(r.device_type, r.device_type),
                MEDIA_LABELS.get(r.media_type, r.media_type),
                r.make, r.model, r.date_taken, r.file_size,
                "是" if r.has_exif_date else "否",
                STATUS_LABELS.get(r.status, ("", r.status))[1],
                r.file_hash, r.dup_of, r.error_msg,
                r.extra_info.get("_meta_written", ""),
                r.extra_info.get("document_score", ""),
                r.extra_info.get("nsfw_score", ""),
                r.extra_info.get("route_reason", ""),
                r.extra_info.get("doc_cache_hit", ""),
                r.extra_info.get("nsfw_cache_hit", ""),
            ])
    logger.info("CSV 报告已生成: %s", csv_path)

    return html_path, csv_path
