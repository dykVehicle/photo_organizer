import os

path = r"D:\Program Files (x86)\baidu\BaiduNetdisk\users\815a62d4a1e10b6a77a0e87bf69f2673\localdata.dat"
with open(path, 'rb') as f:
    data = f.read()

for enc in ['utf-8', 'gbk', 'utf-16-le']:
    try:
        text = data.decode(enc, errors='replace')
        for kw in ['All_', 'H:\\', 'Apple', 'iPhone', 'sync', 'backup', '同步', '备份', '2019-Q2']:
            idx = text.find(kw)
            if idx >= 0:
                start = max(0, idx - 30)
                end = min(len(text), idx + 70)
                print(f"[{enc}] Found '{kw}' at {idx}: ...{repr(text[start:end])}...")
    except:
        pass

print(f"\nFile size: {len(data)} bytes")
