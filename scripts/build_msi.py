"""Build a per-user MSI from the standalone EXE. Requires x64 CPython 3.12."""

from hashlib import sha256
import msilib as msi
from msilib import schema, sequence
from uuid import UUID, uuid5

from build_exe import DIST, NAME, ROOT, VERSION

UPGRADE = "{3ADE37E2-791F-4C50-989E-98555E631A19}"
COMPONENT = "{88995B06-0E52-4BCC-BF96-54883C25F313}"
EXE = DIST / f"{NAME}.exe"
MSI = DIST / f"{NAME}.msi"


def build():
    if not msi.Win64 or not EXE.is_file():
        raise SystemExit("Build the standalone EXE first and use x64 Python.")
    product = "{" + str(uuid5(UUID(UPGRADE), VERSION)).upper() + "}"
    db = msi.init_database(str(MSI), schema, "Codex History", product, VERSION, "djw0514")
    info = db.GetSummaryInformation(2)
    info.SetProperty(msi.PID_WORDCOUNT, 10)  # Compressed, per-user, no elevation.
    info.Persist()
    del info

    def add(table, *rows):
        msi.add_data(db, table, rows)

    add(
        "Property",
        ("UpgradeCode", UPGRADE),
        ("ARPNOMODIFY", "1"),
        ("ARPPRODUCTICON", "AppIcon.exe"),
        ("SecureCustomProperties", "OLDVERSION;NEWVERSION"),
        ("ARPURLINFOABOUT", "https://github.com/djw0514/codex-history"),
    )
    add("Icon", ("AppIcon.exe", msi.Binary(str(ROOT / "scripts/codex-history.ico"))))
    add(
        "Upgrade",
        (UPGRADE, None, VERSION, None, 1, None, "OLDVERSION"),
        (UPGRADE, VERSION, None, None, 2, None, "NEWVERSION"),
    )
    add("LaunchCondition", ("Installed OR NOT NEWVERSION", "A newer version is already installed."))
    add(
        "Directory",
        ("TARGETDIR", None, "SourceDir"),
        ("LocalAppDataFolder", "TARGETDIR", "."),
        ("UserPrograms", "LocalAppDataFolder", "Programs"),
        ("INSTALLDIR", "UserPrograms", "CODEXH~1|CodexHistory"),
        ("DesktopFolder", "TARGETDIR", "."),
        ("ProgramMenuFolder", "TARGETDIR", "."),
    )
    add("Feature", ("Main", None, "Codex History", None, 1, 1, "INSTALLDIR", 0))
    add("Component", ("App", COMPONENT, "INSTALLDIR", 260, None, "InstalledVersion"))
    add("FeatureComponents", ("Main", "App"))
    add(
        "Registry",
        ("InstalledVersion", 1, r"Software\djw0514\CodexHistory", "Version", VERSION, "App"),
    )
    add(
        "File",
        ("MainExe", "App", "CODEXH~1.EXE|CodexHistory.exe", EXE.stat().st_size, VERSION + ".0", None, 512, 1),
    )
    add("RemoveFile", ("CleanFolder", "App", None, "INSTALLDIR", 2))
    for location in ("DesktopFolder", "ProgramMenuFolder"):
        add(
            "Shortcut",
            (
                "Launch" + location,
                location,
                "CODEXH~1|Codex History",
                "App",
                "[#MainExe]",
                None,
                "Manage Codex accounts and browse local conversations",
                None,
                "AppIcon.exe",
                0,
                1,
                "INSTALLDIR",
            ),
        )
    for name in sequence.tables:
        rows = list(getattr(sequence, name))
        if name == "InstallExecuteSequence":
            msi.change_sequence(rows, "RemoveExistingProducts", 1510)
        if name in ("InstallExecuteSequence", "InstallUISequence"):
            msi.change_sequence(rows, "LaunchConditions", 250)
        add(name, *(row for row in rows if row[2] > 0))
    cab = msi.CAB("codex.cab")
    cab.append(str(EXE), EXE.name, "MainExe")
    cab.commit(db)
    db.Commit()


if __name__ == "__main__":
    build()
    hashes = "".join(
        f"{sha256(file.read_bytes()).hexdigest()}  {file.name}\n" for file in (MSI, EXE)
    )
    (DIST / "SHA256SUMS.txt").write_text(hashes, encoding="ascii", newline="\n")
    print(hashes)
