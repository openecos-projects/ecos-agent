# Linux onedir. Keep package data discoverable through importlib.resources.
from pathlib import Path

src = Path(SPECPATH).parent / "src"
pkg = src / "ecos_agent"
a = Analysis(
    [str(pkg / "__main__.py")],
    pathex=[str(src)],
    datas=[
        (str(pkg / "contracts/mcp_contract.v1.json"), "ecos_agent/contracts"),
        (str(pkg / "contracts/diagnostic-playbook-routing.v1.json"), "ecos_agent/contracts"),
        (str(pkg / "knowledge/playbooks/*.md"), "ecos_agent/knowledge/playbooks"),
    ],
    hiddenimports=["ecos_agent.knowledge.playbooks"],
    excludes=[
        "torch", "numpy", "scipy", "klayout", "pandas", "matplotlib", "tkinter",
        "pytest", "jsonschema", "chipcompiler", "fecompiler", "IPython",
    ],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ecos-agent", console=True, upx=False)
bundle = COLLECT(exe, a.binaries, a.datas, name="ecos-agent", upx=False)
