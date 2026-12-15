from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation_seed.campaign_bridge import (
    CampaignBridgeError,
    campaign_vehicle_to_car,
    write_campaign_vehicle_car,
)
from automation_seed.dotcar import Table, dump_binary, dump_lua, parse, parse_binary


PROJECT = "A" * 32
MODEL = "B" * 32
TRIM = "C" * 32
FAMILY = "D" * 32
VARIANT = "E" * 32
NEW_IDS = {
    "Model": "1" * 32,
    "Trim": "2" * 32,
    "Family": "3" * 32,
    "Variant": "4" * 32,
}


def _table(**fields) -> bytes:
    result = Table()
    for key, value in fields.items():
        result.set(key, value)
    return dump_binary(result)


def _campaign_db(path: Path, *, two_trims: bool = False) -> None:
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE CarProjects (UID TEXT, MUID TEXT, GameVersion INTEGER);
        CREATE TABLE EngineProjects (UID TEXT, FamilyUID TEXT);
        CREATE TABLE Models (UID TEXT, Name TEXT, GameVersion INTEGER, BodyFamily BLOB, TechPool BLOB);
        CREATE TABLE Trims (UID TEXT, MUID TEXT, VUID TEXT, Name TEXT, GameVersion INTEGER, BodyVariant BLOB,
                            EnginePoint BLOB, DriveType TEXT, GearboxType TEXT, Fixtures BLOB);
        CREATE TABLE Families (UID TEXT, Name TEXT, GameVersion INTEGER, BlockConfig TEXT, TechPool BLOB);
        CREATE TABLE Variants (UID TEXT, FUID TEXT, Name TEXT, GameVersion INTEGER, AFR REAL, AFRLean REAL,
                               RockerSettings BLOB, TechPool BLOB, AdditionalData BLOB);
        CREATE TABLE TrimPricing (TUID TEXT, BasePrice REAL, DepositFraction REAL);
        CREATE TABLE TrimDealerPricing (TUID TEXT, DealerMargin REAL, Region TEXT);
        """
    )
    db.execute("INSERT INTO CarProjects VALUES (?, ?, ?)", (PROJECT, MODEL, 2608310000))
    db.execute("INSERT INTO EngineProjects VALUES (?, ?)", ("F" * 32, FAMILY))
    db.execute(
        "INSERT INTO Models VALUES (?, ?, ?, ?, ?)",
        (MODEL, "Native Model", 2608310000, _table(FamilyUID="0" * 32, UID="9" * 32), _table(Model=4)),
    )
    trim_rows = [(TRIM, MODEL, VARIANT, "AI Trim", 2608310000, _table(UID="8" * 32),
                  _table(X=1.0), "Drive_RWD_Name", "Gearbox_Manual_Name", _table())]
    if two_trims:
        trim_rows.append(("6" * 32, MODEL, VARIANT, "Other Trim", 2608310000, _table(UID="7" * 32),
                          _table(X=2.0), "Drive_RWD_Name", "Gearbox_Manual_Name", _table()))
    db.executemany("INSERT INTO Trims VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", trim_rows)
    db.execute(
        "INSERT INTO Families VALUES (?, ?, ?, ?, ?)",
        (FAMILY, "AI Family", 2608310000, "EngBlock_Inl4_Name", _table(Family=5)),
    )
    db.execute(
        "INSERT INTO Variants VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (VARIANT, FAMILY, "AI Variant", 2608310000, 14.7, 16.0, dump_binary(None),
         _table(Variant=5), _table(Compression=9.0)),
    )
    db.execute("INSERT INTO TrimPricing VALUES (?, ?, ?)", (TRIM, 10000.0, 0.1))
    db.executemany(
        "INSERT INTO TrimDealerPricing VALUES (?, ?, ?)",
        [(TRIM, 0.1, "East"), (TRIM, 0.2, "West")],
    )
    db.commit()
    db.close()


class CampaignVehicleBridgeTests(unittest.TestCase):
    def test_extracts_core_records_remaps_links_and_preserves_serialized_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "campaign.db"
            _campaign_db(path)
            before = path.read_bytes()
            result = campaign_vehicle_to_car(path, ids=NEW_IDS)
            after = path.read_bytes()
        self.assertEqual(before, after)
        self.assertEqual(result.project_uid, PROJECT)
        self.assertEqual(result.source_uids, {
            "Model": MODEL, "Trim": TRIM, "Family": FAMILY, "Variant": VARIANT,
        })
        self.assertEqual(result.output_uids, NEW_IDS)
        self.assertEqual(result.game_version, 2608310000)
        car = parse(result.car_bytes)
        self.assertEqual(car.get("Version"), 2608310000.0)
        self.assertEqual(car.table("Trim").get("MUID"), NEW_IDS["Model"].encode())
        self.assertEqual(car.table("Trim").get("VUID"), NEW_IDS["Variant"].encode())
        self.assertEqual(car.table("Variant").get("FUID"), NEW_IDS["Family"].encode())
        self.assertEqual(car.table("Variant").get("AFR"), 14.7)
        self.assertEqual(car.table("Variant").get("AFRLean"), 16.0)
        self.assertIsInstance(car.table("Model").get("BodyFamily"), Table)
        self.assertIsInstance(car.table("Trim").get("EnginePoint"), Table)
        self.assertIsNone(car.table("Variant").get("RockerSettings"))
        self.assertEqual(car.table("Variant").table("AdditionalData").get("Compression"), 9.0)
        self.assertEqual(car.table("TrimPricing").get("TUID"), NEW_IDS["Trim"].encode())
        regional = car.table("TrimDealerPricing")
        self.assertEqual(len(regional.entries), 2)
        self.assertEqual(regional.get(1.0).get("TUID"), NEW_IDS["Trim"].encode())
        self.assertEqual(regional.get(2.0).get("Region"), b"West")
        self.assertEqual(parse_binary(dump_binary(car.table("Model"))).get("Name"), b"Native Model")

    def test_requires_explicit_trim_for_multi_trim_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "campaign.db"
            _campaign_db(path, two_trims=True)
            with self.assertRaisesRegex(CampaignBridgeError, "multiple trims"):
                campaign_vehicle_to_car(path, ids=NEW_IDS)

    def test_rejects_wrong_engine_project_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "campaign.db"
            _campaign_db(path)
            db = sqlite3.connect(path)
            db.execute("UPDATE EngineProjects SET FamilyUID=?", ("9" * 32,))
            db.commit()
            db.close()
            with self.assertRaisesRegex(CampaignBridgeError, "not linked to an EngineProject"):
                campaign_vehicle_to_car(path, ids=NEW_IDS)

    def test_rejects_reused_and_duplicate_record_uids(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "campaign.db"
            _campaign_db(path)
            reused = dict(NEW_IDS, Model=MODEL)
            with self.assertRaisesRegex(CampaignBridgeError, "must not reuse"):
                campaign_vehicle_to_car(path, ids=reused)
            duplicate = dict(NEW_IDS, Variant=NEW_IDS["Family"])
            with self.assertRaisesRegex(CampaignBridgeError, "distinct"):
                campaign_vehicle_to_car(path, ids=duplicate)

    def test_checks_existing_sandbox_record_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            campaign = root / "campaign.db"
            sandbox = root / "sandbox.db"
            _campaign_db(campaign)
            db = sqlite3.connect(sandbox)
            for table in ("Models", "Trims", "Families", "Variants"):
                db.execute(f"CREATE TABLE {table} (UID TEXT)")
            db.execute("INSERT INTO Models VALUES (?)", (NEW_IDS["Model"],))
            db.commit()
            db.close()
            with self.assertRaisesRegex(CampaignBridgeError, "collide with an existing Sandbox"):
                campaign_vehicle_to_car(campaign, ids=NEW_IDS, sandbox_database=sandbox)

    def test_write_is_exclusive_and_preserves_existing_artifact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            campaign = root / "campaign.db"
            _campaign_db(campaign)
            output = root / "nested" / "generated.car"
            vehicle = write_campaign_vehicle_car(campaign, output, ids=NEW_IDS)
            self.assertEqual(output.read_bytes(), vehicle.car_bytes)
            with self.assertRaisesRegex(CampaignBridgeError, "Refusing to overwrite"):
                write_campaign_vehicle_car(campaign, output, ids=NEW_IDS)
            self.assertEqual(output.read_bytes(), vehicle.car_bytes)

    def test_namespace_generates_repeatable_ids_and_reference_copyright(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            campaign = root / "campaign.db"
            reference_path = root / "reference.car"
            _campaign_db(campaign)
            reference = Table()
            reference.set("Copyright", "Generator metadata")
            reference_path.write_bytes(dump_lua(reference))
            options = {"id_namespace": "5f546d14-11d3-4c82-b60a-b599387ef338", "reference_car": reference_path}
            first = campaign_vehicle_to_car(campaign, **options)
            second = campaign_vehicle_to_car(campaign, **options)
        self.assertEqual(first.output_uids, second.output_uids)
        self.assertEqual(parse(first.car_bytes).get("Copyright"), b"Generator metadata")


if __name__ == "__main__":
    unittest.main()
