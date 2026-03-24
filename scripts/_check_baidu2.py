import os, glob, sqlite3

users_dir = r"D:\Program Files (x86)\baidu\BaiduNetdisk\users"

for xml_file in glob.glob(os.path.join(users_dir, "*", "PersonalSetting.xml")):
    print(f"\n=== {xml_file} ===")
    with open(xml_file, 'r', encoding='utf-8', errors='replace') as f:
        content = f.read()
    for kw in ['sync', 'backup', 'auto', 'H:\\', 'All_', 'Apple', 'iPhone', '同步', '备份', '自动', 'delete', '删除']:
        idx = content.lower().find(kw.lower())
        if idx >= 0:
            start = max(0, idx - 40)
            end = min(len(content), idx + 60)
            print(f"  Found '{kw}' at {idx}: ...{content[start:end]}...")

active_db = os.path.join(users_dir, "815a62d4a1e10b6a77a0e87bf69f2673", "BaiduYunGuanjia.db")
if os.path.exists(active_db):
    print(f"\n=== Checking {active_db} ===")
    try:
        conn = sqlite3.connect(active_db)
        cur = conn.cursor()
        tables = cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        print(f"Tables: {[t[0] for t in tables]}")
        for t in tables:
            tname = t[0]
            try:
                cols = cur.execute(f"PRAGMA table_info({tname})").fetchall()
                col_names = [c[1] for c in cols]
                if any('path' in c.lower() or 'file' in c.lower() or 'dir' in c.lower() for c in col_names):
                    print(f"\n  Table '{tname}' columns: {col_names}")
                    rows = cur.execute(f"SELECT * FROM {tname} LIMIT 3").fetchall()
                    for r in rows:
                        print(f"    {r}")
            except:
                pass
        conn.close()
    except Exception as e:
        print(f"Error: {e}")
