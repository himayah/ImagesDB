import sys

from imgdb_gui.pyexec import python_env, python_executable


def test_python_executable_resolves_to_base_interpreter():
    base = getattr(sys, "_base_executable", sys.executable)
    assert python_executable() == base


def test_python_env_sets_launcher_var_only_when_relayed():
    env = python_env()
    assert env.get("PATH") == __import__("os").environ.get("PATH")
    base = getattr(sys, "_base_executable", sys.executable)
    if base != sys.executable:
        assert env["__PYVENV_LAUNCHER__"] == sys.executable
    else:
        assert "__PYVENV_LAUNCHER__" not in env
