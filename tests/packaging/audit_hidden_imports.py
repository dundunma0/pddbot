import re, importlib.util, sys
from collections import defaultdict
warn = open(r"build\pyinstaller\pddbot\warn-pddbot.txt", encoding="utf-8", errors="replace").read().splitlines()
pat = re.compile(r"^missing module named '?([A-Za-z_][\w.]*)'? - imported by (.*)$")
mods = defaultdict(list)
for line in warn:
    m = pat.match(line)
    if not m: continue
    name, importers = m.group(1), m.group(2)
    top = name.split(".")[0]
    if top in sys.stdlib_module_names: continue
    try:
        spec = importlib.util.find_spec(top)
    except Exception:
        spec = None
    if spec is not None:
        mods[top].append((name, importers[:110]))
print("installed-but-missing top modules:", len(mods))
for top, items in sorted(mods.items()):
    print("== ", top, " count=", len(items))
    for n, imp in items[:3]:
        print("    ", n, "<-", imp)
