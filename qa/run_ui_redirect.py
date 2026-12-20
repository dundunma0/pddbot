import importlib.util, sys, pathlib, os
mod_path = pathlib.Path(sys.argv[1]).resolve()
ev = pathlib.Path(sys.argv[2]).resolve()
spec = importlib.util.spec_from_file_location("ui_test_mod", mod_path)
mod = importlib.util.module_from_spec(spec)
sys.modules["ui_test_mod"] = mod
spec.loader.exec_module(mod)
mod.EVIDENCE = ev
if hasattr(mod, "SELFTEST_DIR"):
    mod.SELFTEST_DIR = ev / "selftest"
rc = mod.main()
print(f"[redirect-runner] {mod_path.name} rc={rc} evidence={ev}")
sys.exit(rc if isinstance(rc, int) else 0)
