import hashlib
from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

from automation_seed.beam_validation import validate_beamng_export


_JBEAM = """{
  "synthetic": {
    /* Optional commas and scope modifiers are valid in BeamNG. */
    "slotType": "main"
    "nodes": [["id", "posX", "posY", "posZ"], {"nodeWeight": 1}, ["a", 0, 0, 0] ["b", 1, 0, 0]]
    "beams": [["id1:", "id2:"], ["a", "b"],],
    "flexbodies": [["mesh"], ["chassis"]],
    "powertrain": [["type", "name", "inputName"], ["camsoEngine", "mainEngine", "dummy"]],
    "information": {"name": "https://example.test/"},
  },
}"""
_DAE = """<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema">
    <library_geometries>
        <geometry id="chassis"><mesh><triangles count="1"/></mesh></geometry>
    </library_geometries>
</COLLADA>"""


class BeamValidationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "synthetic.zip"

    def export(self, *, jbeam=_JBEAM, dae=_DAE, extras=()):
        with zipfile.ZipFile(self.path, "w") as archive:
            archive.writestr("vehicles/synthetic/synthetic.jbeam", jbeam)
            archive.writestr("vehicles/synthetic/chassis.dae", dae)
            for name, data in extras:
                archive.writestr(name, data)

    def test_identifies_and_hashes_valid_archive(self):
        self.export()
        report = validate_beamng_export(self.path, expected_model="synthetic")
        self.assertTrue(report.valid, report.errors)
        self.assertEqual(report.model, "synthetic")
        self.assertEqual(report.members, 2)
        self.assertEqual(report.sha256, hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertFalse(report.warnings)

    def test_rejects_absent_requested_model(self):
        self.export()
        self.assertFalse(validate_beamng_export(self.path, expected_model="other").valid)

    def test_rejects_missing_powertrain(self):
        self.export(jbeam=_JBEAM.replace("camsoEngine", "manualGearbox"))
        self.assertIn("engine or motor", validate_beamng_export(self.path).errors[0])

    def test_rejects_nonfinite_physics(self):
        self.export(jbeam=_JBEAM.replace('["b", 1,', '["b", 1e1000,'))
        self.assertIn("nonfinite", validate_beamng_export(self.path).errors[0])

    def test_rejects_duplicate_and_traversal_members(self):
        for name in ("vehicles/SYNTHETIC/CHASSIS.DAE", "vehicles/synthetic/../chassis.dae"):
            with self.subTest(name=name):
                self.export(extras=((name, "other"),))
                self.assertFalse(validate_beamng_export(self.path).valid)

    def test_rejects_duplicate_identical_zip_paths(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.export(extras=(("vehicles/synthetic/chassis.dae", _DAE),))
        self.assertIn("repeated ZIP member", validate_beamng_export(self.path).errors[0])

    def test_rejects_crc_mismatch(self):
        self.export()
        altered = _DAE.replace("chassis", "broken!")
        self.path.write_bytes(self.path.read_bytes().replace(_DAE.encode(), altered.encode()))
        self.assertIn("CRC mismatch", validate_beamng_export(self.path).errors[0])

    def test_rejects_malformed_or_entity_using_mesh(self):
        for dae in ("<COLLADA>", '<!DOCTYPE COLLADA [<!ENTITY x "entity">]>' + _DAE):
            with self.subTest(dae=dae):
                self.export(dae=dae)
                self.assertFalse(validate_beamng_export(self.path).valid)

    def test_advise_if_shared_mesh_reference_cannot_be_resolved(self):
        self.export(jbeam=_JBEAM.replace('["chassis"]', '["shared_mesh"]'))
        report = validate_beamng_export(self.path)
        self.assertTrue(report.valid)
        self.assertIn("1 flexbody mesh", report.warnings[0])

    def test_rejects_truncated_zip(self):
        self.path.write_bytes(b"PK")
        self.assertFalse(validate_beamng_export(self.path).valid)

    def test_accepts_exporter_delimiter_and_warns_about_duplicate_palette_names(self):
        info = '{"paints":{"Black":{"foo":1},"Black":{"foo":2}}}'
        self.export(jbeam=_JBEAM + ",", extras=(("vehicles/synthetic/info.json", info),))
        report = validate_beamng_export(self.path)
        self.assertTrue(report.valid)
        self.assertIn("repeats 1 property", report.warnings[0])

    def test_rejects_missing_model_texture(self):
        material = '{"skin":{"Stages":[{"baseColorMap":"skin.dds"}]}}'
        self.export(extras=(("vehicles/synthetic/car.materials.json", material),))
        self.assertIn("missing model texture", validate_beamng_export(self.path).errors[0])

    def test_warns_on_redundant_exporter_commas_in_jbeam(self):
        self.export(jbeam=_JBEAM.replace('["b", 1,', '["b",, 1,', 1))
        report = validate_beamng_export(self.path)
        self.assertTrue(report.valid)
        self.assertIn("redundant JBeam commas", "\n".join(report.warnings))

    def test_accepts_png_reference_to_bundled_dds(self):
        material = '{"skin":{"Stages":[{"baseColorMap":"/vehicles/synthetic/skin.png"}]}}'
        self.export(extras=(
            ("vehicles/synthetic/car.materials.json", material),
            ("vehicles/synthetic/skin.dds", b"DDS "),
        ))
        self.assertTrue(validate_beamng_export(self.path).valid)
