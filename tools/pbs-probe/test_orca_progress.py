"""Synthetic ORCA output only. No calculation or process access."""
import unittest

from orca_progress import Progress


class OrcaProgressTests(unittest.TestCase):
    def test_all_chunk_boundaries(self):
        data = (b"\xff\xfe unrelated\n  * GEOMETRY OPTIMIZATION CYCLE    5  *\r\n"
                b"SCF ITERATIONS\n *** SCF CONVERGED AFTER 12 CYCLES ***\r\n"
                b"*** SMARTSCF CONVERGED AFTER    1 MACROITERATION ***\r\n"
                b"Total SCF time: 0 days 0 hours 1 min 5 sec 284 msec\n"
                b"Total gradient time: 3.05 seconds\n"
                b" * THE OPTIMIZATION HAS CONVERGED *\n"
                b"VIBRATIONAL FREQUENCIES\nCHEMICAL SHIELDING SUMMARY (ppm)\n"
                b"****ORCA TERMINATED NORMALLY****\n")
        expected = [
            dict(event="geometry_cycle", cycle=5), dict(event="scf_iterations_header"),
            dict(event="scf_converged", cycles=12), dict(event="smartscf_converged", macroiterations=1),
            dict(event="scf_time", seconds=65.284),
            dict(event="gradient_time", seconds=3.05), dict(event="optimization_converged"),
            dict(event="vibrational_frequencies"), dict(event="shielding_summary"),
            dict(event="normal_termination"),
        ]
        for i in range(len(data) + 1):
            stream = Progress()
            self.assertEqual(stream.feed(data[:i]) + stream.feed(data[i:]), expected)

    def test_smartscf_distinct_across_read_windows(self):
        for size in (1024, 16 * 1024):
            with self.subTest(size=size):
                stream = Progress()
                prefix = b"SMARTSCF CONVERGED AFTER 7 MACRO"
                chunk = b"x" * (size - len(prefix) - 1) + b"\n" + prefix
                self.assertEqual(stream.feed(chunk), [])
                self.assertEqual(stream.feed(b"ITERATIONS"), [])
                self.assertEqual(stream.feed(b"\nSCF CONVERGED AFTER 7 CYCLES\n"), [
                    dict(event="smartscf_converged", macroiterations=7),
                    dict(event="scf_converged", cycles=7),
                ])

    def test_smartscf_missing_or_ambiguous(self):
        self.assertEqual(Progress().feed(
            b"SMARTSCF CONVERGED AFTER 7 CYCLES\nSCF CONVERGED AFTER 7 MACROITERATIONS\n"
            b"SMARTSCF NOT CONVERGED AFTER 7 MACROITERATIONS\n"
            b"CP-SMARTSCF CONVERGED AFTER 7 MACROITERATIONS\n"
            b"SMARTSCF CONVERGED AFTER MACROITERATIONS\n"
            b"SMARTSCF CONVERGED AFTER 7 MACROITERATIONS /private/path\n"
            b"SMARTSCF CONVERGED AFTER 7\nMACROITERATIONS\n"
            b"SMARTSCF CONVERGED AFTER 7 MACROITERATIONS"), [])

    def test_summary_rows_are_explicitly_separate(self):
        stream = Progress()
        self.assertEqual(stream.feed(b"SCF iterations ... 21 sec\nTimings for individual modu"), [])
        self.assertEqual(stream.feed(
            b"les:\n---\nSum of individual times ... 208.0 sec (= 3.467 min)\n"
            b"SCF   iterations   ... 2.000 sec (= 0.033 min)\n"
            b"SCF Gradient Evaluation ... 4.00 sec (= 0.067 min) 2.0 %\n"
            b"SCF Response ... 3.000 sec\nPrivate Label ... 1.5 sec\n"
            b"ORCA TERMINATED NORMALLY\nSCF Response ... 7 sec\n"),
            [dict(event="module_time", module="scf_iterations", seconds=2.),
             dict(event="module_time", module="scf_gradient", seconds=4.),
             dict(event="module_time", module="scf_response", seconds=3.),
             dict(event="normal_termination")])

    def test_ignore_ambiguous_or_malformed_evidence(self):
        self.assertEqual(Progress().feed(
            b"CP-SCF CONVERGED AFTER 10 CYCLES\nSCF NOT CONVERGED AFTER 2 CYCLES\n"
            b"SCF CONVERGED AFTER 2 CYCLES arbitrary text\nSCF CONVERGED AFTER 5 CYCLES\xff\n"
            b"***SCF CONVERGED AFTER 8 CYCLES\x00***\n| 12> GEOMETRY OPTIMIZATION CYCLE 50\n"
            b"SCF CONVERGED AFTER 999999999999999 CYCLES\nGEOMETRY OPTIMIZATION CYCLE -1\n"
            b"Total SCF time: nan sec\nTotal SCF time: 3\nTotal gradient time: 0.3 sec 4 msec\n"
            b"Total SCF time: 0 days 1 hour 62 minutes 15 seconds\n"
            b"Total SCF time: 3 sec /private/path\n"
            b"FINAL SINGLE POINT ENERGY -133.777\nC 1.0 2.0 3.0\n"), [])

    def test_skip_partial_and_discard_oversize_lines(self):
        stream = Progress(skip_partial=True)
        self.assertEqual(stream.feed(b"SCF CONVERGED AFTER 4"), [])
        self.assertEqual(stream.feed(b" CYCLES\n" + b"x" * 1000000), [])
        self.assertEqual(stream.feed(b"GEOMETRY OPTIMIZATION CYCLE 1\n"
                                     b"*** SCF CONVERGED AFTER 1 CYCLE ***"), [])
        self.assertEqual(stream.feed(b"\n"), [dict(event="scf_converged", cycles=1)])

    def test_bounded_event_count_and_resume(self):
        stream = Progress()
        events = stream.feed(b"SCF CONVERGED AFTER 2 CYCLES\n" * 100 + b"GEOMETRY OPTIM")
        self.assertEqual(len(events), 32)
        self.assertEqual(events[-1], dict(event="truncated"))
        self.assertEqual(stream.feed(b"IZATION CYCLE 5\n"), [dict(event="geometry_cycle", cycle=5)])


if __name__ == "__main__":
    unittest.main()
