import sqlite3

db_path = r"D:\Program Files (x86)\baidu\BaiduNetdisk\users\815a62d4a1e10b6a77a0e87bf69f2673\BaiduYunGuanjia.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

print("=== upload_history_file (recent) ===")
rows = cur.execute("SELECT * FROM upload_history_file ORDER BY op_endtime DESC LIMIT 20").fetchall()
for r in rows:
    print(r)

print("\n=== upload_file (active tasks) ===")
rows = cur.execute("SELECT * FROM upload_file LIMIT 10").fetchall()
for r in rows:
    print(r)

print("\n=== backup_file (auto backup) ===")
rows = cur.execute("SELECT * FROM backup_file WHERE base_dir LIKE '%H:%' OR base_dir LIKE '%All_%' OR local_filename LIKE '%Apple%' OR local_filename LIKE '%iPhone%' LIMIT 20").fetchall()
if rows:
    for r in rows:
        print(r)
else:
    print("No backup entries matching H: or All_ or Apple/iPhone")
    rows = cur.execute("SELECT COUNT(*) FROM backup_file").fetchone()
    print(f"Total backup_file rows: {rows[0]}")
    rows = cur.execute("SELECT * FROM backup_file LIMIT 5").fetchall()
    for r in rows:
        print(r)

conn.close()
