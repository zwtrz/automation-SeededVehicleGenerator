import unittest
from automation_seed.replay import encode, decode


class ReplayTests(unittest.TestCase):
    def test_exact_seed_attempt_and_checksum(self):
        job = dict(seed=" São\r\n🚗 ", generation_profile="playable-v3", candidate_index=2,
                   edge_biased=True, fingerprint="a"*64,
                   design=dict(automation_build="25030173", catalog_fingerprint="b"*64))
        code = encode(job)
        self.assertEqual(decode(code)["seed"], job["seed"])
        self.assertEqual(decode(code)["attempt"], 2)
        for bad in (code + "x", code.replace("AS1", "AS2"), "a"*90000, encode(dict(job,candidate_index=8))):
            with self.assertRaises(ValueError):
                decode(bad)
