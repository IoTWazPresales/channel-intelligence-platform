"""Run pytest with every DB URL on cip_test (ALLOW_TESTS_ON_DEV_DB unset), plus the benchmark's
isolated python-calamine until the venv has it. Usage: pytest_cip_test.py <pytest args>"""
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import common

    common.pin("cip_test")
    # pin() loads .env into the process; leave the auth mode to conftest (stub), as a plain pytest run does.
    os.environ.pop("CIP_AUTH_MODE", None)
    pylib = common.OUT / "pylib"
    if pylib.is_dir():
        sys.path.insert(0, str(pylib))
        # Child processes (the CST preview pool) inherit this.
        os.environ["PYTHONPATH"] = os.pathsep.join([str(pylib), str(common.API_ROOT), os.environ.get("PYTHONPATH", "")])
    print("DATABASE_URL_SYNC db =", os.environ["DATABASE_URL_SYNC"].rsplit("/", 1)[-1].split("?")[0], flush=True)

    import pytest

    sys.exit(pytest.main(sys.argv[1:]))
