import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from automation_seed.catalog import CatalogError, build_design, load_catalog
from automation_seed.dotcar import Table, dump_binary, dump_lua, parse


def uid(value):
    return f"{value:032X}"


def table_bytes(**fields):
    table = Table()
    for key, value in fields.items():
        table.set(key, value)
    return dump_binary(table)


def make_database(path):
    body_a = table_bytes(UID=uid(30), FamilyUID=uid(40), ModID="")
    body_b = table_bytes(UID=uid(31), FamilyUID=uid(40), ModID="759")
    mount = table_bytes(X=2, Y=0, Z=0)
    extra = table_bytes(X=4, Y=0, Z=0)
    config = ("Drive", "Box", mount, mount, 0.5)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE Models (
                UID TEXT PRIMARY KEY, InternalDays INTEGER, BodyFamily BLOB, Chassis TEXT,
                EnginePlacement TEXT, FrontSuspension TEXT, RearSuspension TEXT
            );
            CREATE TABLE Trims (
                UID TEXT PRIMARY KEY, MUID TEXT, VUID TEXT, InternalDays INTEGER, BodyVariant BLOB,
                DriveType TEXT, GearboxType TEXT, EnginePoint BLOB, GearboxPoint BLOB, RatioSpacing REAL
            );
            CREATE TABLE Families (UID TEXT PRIMARY KEY, InternalDays INTEGER, BlockConfig TEXT);
            CREATE TABLE Variants (
                UID TEXT PRIMARY KEY, FUID TEXT, InternalDays INTEGER, GameVersion INTEGER,
                AspirationType TEXT, Capacity REAL, RockerSettings BLOB, AdditionalData BLOB,
                Compression REAL, CamProfileSetting REAL, RPMLimit REAL
            );
            CREATE TABLE EngineResults (UID TEXT PRIMARY KEY, PeakPower REAL);
            CREATE TABLE TrimResults (UID TEXT PRIMARY KEY, Weight REAL);
        """)
        db.execute("INSERT INTO Models VALUES (?,?,?,?,?,?,?)", (uid(1), 1, body_a, "Chassis", "Front", "Struts", "Solid"))
        db.executemany("INSERT INTO Trims VALUES (?,?,?,?,?,?,?,?,?,?)", (
            (uid(5), uid(1), uid(13), 1, body_a, *config),
            (uid(4), uid(1), uid(12), 1, body_a, "Drive", "Box", mount, extra, 0.5),
            (uid(3), uid(1), uid(11), 1, body_a, *config),
            (uid(2), uid(1), uid(10), 1, body_a, *config),
            (uid(6), uid(1), uid(10), 1, body_b, *config),
        ))
        db.executemany("INSERT INTO Families VALUES (?,?,?)", ((uid(20), 1, "Inline"), (uid(21), 1, "Boxer")))
        db.executemany("INSERT INTO Variants VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            (uid(variant_id), uid(family_id), day, 2601090000, "Natural", 1.4, b"\x01-", mount, 8.5, 0.5, 4800)
            for variant_id, family_id, day in ((10, 20, 1), (11, 21, 1), (12, 21, 1), (13, 21, 2))
        ))
        db.execute("INSERT INTO EngineResults VALUES (?,?)", (uid(10), 85.0))
        db.execute("INSERT INTO TrimResults VALUES (?,?)", (uid(2), 990.0))
    return path


class CatalogTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = make_database(Path(scratch.name) / "catalog db.sqlite")
        self.catalog = load_catalog(self.path)

    def test_deterministic_source_index_and_compatible_alternatives(self):
        self.assertEqual([design.trim_uid for design in self.catalog.designs], [uid(n) for n in (2, 3, 4, 5)])
        primary = self.catalog.find_design(uid(2))
        self.assertEqual(primary.body_family_uid, uid(40))
        self.assertEqual(primary.body_variant_uid, uid(30))
        self.assertEqual(primary.year, 1940)
        self.assertEqual(primary.source_power, 85.0)
        self.assertEqual(primary.source_weight, 990.0)
        self.assertEqual([d.trim_uid for d in self.catalog.compatible_engines(primary)], [uid(3)])
        self.assertEqual(load_catalog(self.path).fingerprint, self.catalog.fingerprint)

    def test_build_composed_design_with_fresh_record_references(self):
        original = self.path.read_bytes()
        primary = self.catalog.find_design(uid(2))
        alternative, = self.catalog.compatible_engines(primary)
        ids = dict(zip(("Model", "Trim", "Family", "Variant"), (uid(i) for i in range(100, 104))))
        built = build_design(self.catalog, primary, version=2608310000, ids=ids, engine=alternative)
        rebuilt = parse(dump_lua(built))
        self.assertEqual(rebuilt.table("Family").get("BlockConfig"), b"Boxer")
        self.assertEqual(rebuilt.table("Variant").get("FUID"), ids["Family"].encode())
        self.assertEqual(rebuilt.table("Trim").get("MUID"), ids["Model"].encode())
        self.assertEqual(rebuilt.table("Trim").get("VUID"), ids["Variant"].encode())
        self.assertIsNone(rebuilt.table("Variant").get("RockerSettings"))
        self.assertIsInstance(rebuilt.table("Variant").get("AdditionalData"), bytes)
        self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaisesRegex(CatalogError, "matching catalog mounts"):
            build_design(self.catalog, primary, version=2608310000, ids=ids, engine=self.catalog.find_design(uid(4)))

    def test_reject_unknown_database_schema(self):
        wrong = self.path.with_name("wrong.sqlite")
        with closing(sqlite3.connect(wrong)) as db:
            db.execute("CREATE TABLE Models (UID TEXT)")
        with self.assertRaisesRegex(CatalogError, "Unsupported Models schema"):
            load_catalog(wrong)


if __name__ == "__main__":
    unittest.main()
