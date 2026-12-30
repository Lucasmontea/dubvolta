import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import numpy as np

import preparo  # noqa: F401 (o programa no caminho)
import geometry
from sync_engine import Engine, Line


class EdgeTests(unittest.TestCase):
    def test_first_edge_searches_inside_segment_for_matching_frames(self):
        engine = Engine("original", "portugues")
        engine.infoA = {"fps": 30.0}
        engine.infoB = {"fps": 30.0}
        engine.dur_a = 30.0
        engine.pool = ThreadPoolExecutor(2)

        def fake_frames(_side, t, n):
            times = t + np.arange(n, dtype=np.float32) / 30.0
            features = times[:, None, None, None]
            weights = np.ones((n, 1, 1), np.float32)
            return features, weights

        def fake_similarity(a, b):
            ta = a[0][:, 0, 0, 0]
            tb = b[0][:, 0, 0, 0]
            matched = np.abs(ta[:, None] - tb[None, :]) <= 0.75 / 30.0
            return (matched & (ta[:, None] >= 12.2)).astype(np.float32)

        try:
            with patch.object(engine, "_fine_frames", side_effect=fake_frames), \
                    patch.object(geometry, "fine_sim", side_effect=fake_similarity):
                result = engine._edge(10.0, 16.0, Line(1.0, 0.0), "first")
        finally:
            engine.pool.shutdown(wait=True)

        self.assertAlmostEqual(result, 12.2, delta=1 / 30)

    def test_short_match_needs_more_than_one_confirming_sequence(self):
        engine = Engine("original", "portugues")
        segment = {"ts": 10.0, "te": 20.0, "line_s": Line(1.0, 1500.0), "line_e": Line(1.0, 1500.0)}

        with patch.object(engine, "_precise", side_effect=[
                (1512.0, 0.9, 0.1), (1515.0, None, 0.0), (1518.0, None, 0.0)]):
            self.assertFalse(engine._sequence_supported(segment))

        with patch.object(engine, "_precise", side_effect=[
                (1512.0, 0.9, 0.1), (1515.0, 0.9, 0.1), (1518.0, 0.9, 0.1)]):
            self.assertTrue(engine._sequence_supported(segment))

    def test_short_match_rejects_one_unconfirmed_part_of_sequence(self):
        engine = Engine("original", "portugues")
        segment = {"ts": 10.0, "te": 12.1, "line_s": Line(1.0, 1500.0), "line_e": Line(1.0, 1500.0)}

        with patch.object(engine, "_precise", side_effect=[
                (1510.42, 0.9, 0.1), (1511.05, None, 0.0), (1511.68, 0.9, 0.1)]):
            self.assertFalse(engine._sequence_supported(segment))

    def test_rejected_coarse_segment_is_researched_as_an_out_of_order_fragment(self):
        engine = Engine("original", "portugues")
        rejected = [{"start": 10, "end": 20}, {"start": 21, "end": 30}]
        fragment = {"start": 10, "end": 30, "o_start": 1500.0, "o_end": 1500.0, "frag": True}

        def prepare(segment):
            segment.update(ts=2.0, te=6.2, line_s=Line(1.0, 1500.0), line_e=Line(1.0, 1500.0),
                           fine_s=True, fine_e=True)

        with patch("sync_engine.dense.find_fragments", return_value=[fragment]) as find, \
                patch.object(engine, "_frag_ok", return_value=True), \
                patch.object(engine, "_sequence_supported", return_value=False):
            result = engine._retry_rejected_fragments(
                rejected, None, None, None, None, 1.0, 100, prepare)

        self.assertEqual(find.call_args.args[4], [(10, 31)])
        self.assertEqual(result, [fragment])

    def test_unrecovered_part_gets_a_relaxed_search_before_becoming_a_hole(self):
        engine = Engine("original", "portugues")
        rejected = [{"start": 10, "end": 20}]
        fragment = {"start": 10, "end": 20, "o_start": 1500.0, "o_end": 1500.0, "frag": True}

        def prepare(segment):
            segment.update(ts=2.0, te=4.2, line_s=Line(1.0, 1500.0), line_e=Line(1.0, 1500.0),
                           fine_s=True, fine_e=True)

        with patch("sync_engine.dense.find_fragments", side_effect=[[], [fragment]]) as find, \
                patch.object(engine, "_frag_ok", return_value=True), \
                patch.object(engine, "_sequence_supported", return_value=False):
            result = engine._retry_rejected_fragments(
                rejected, None, None, None, None, 1.0, 100, prepare)

        self.assertEqual(find.call_count, 2)
        relaxed_options = {k: v for k, v in find.call_args.kwargs.items() if k != "progress"}
        self.assertEqual(relaxed_options, {"thr": 0.80, "topk": 8, "min_len": 2})
        self.assertEqual(find.call_args.args[4], [(10, 21)])
        self.assertEqual(result, [fragment])

    def test_verified_fragment_survives_ambiguous_fine_offset(self):
        engine = Engine("original", "portugues")
        fragment = {"frag": True, "fine_s": False, "fine_e": False}

        with patch.object(engine, "_sequence_supported", return_value=False) as sequence_supported:
            self.assertTrue(engine._segment_supported(fragment))
            sequence_supported.assert_not_called()

    def test_frag_offset_accepts_high_similarity_plateau_without_sharp_peak(self):
        engine = Engine("original", "portugues")
        engine.infoA = {"fps": 30.0}
        engine.infoB = {"fps": 30.0}
        engine.v = 1.0

        pa = (np.zeros((1, 1, 16, 16), np.float32),
              np.ones((1, 1, 16), np.float32))
        pb = (np.zeros((3, 1, 16, 16), np.float32),
              np.ones((3, 1, 16), np.float32))

        with patch.object(engine, "_fine_frames", side_effect=lambda side, t, n:
                pa if side == "A" else pb), \
                patch("sync_engine.geo_mod.frame_weight", return_value=np.ones(1)), \
                patch("sync_engine.geo_mod.fine_sim",
                      return_value=np.array([[0.96, 0.96, 0.96]], np.float32)):
            result = engine._frag_offset(10.0, 13.0, Line(1.0, 986.0))

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result, 985.6667, delta=1 / 30)

    def _gap_engine(self, content):
        """Motor falso: o frame do original em t só bate com o português em content(t)."""
        engine = Engine("original", "portugues")
        engine.infoA = engine.infoB = {"fps": 30.0}
        engine.dur_a = 60.0

        def frames(side, t, n):
            i = np.ceil(t * 30 - 1e-6) + np.arange(n)
            times = i / 30 if side == "B" else np.array([content(x / 30) for x in i])
            return times[:, None, None, None], np.ones((n, 1, 1), np.float32)

        def sim(a, b):
            return (np.abs(a[0][:, 0, 0, 0][:, None] - b[0][:, 0, 0, 0][None, :]) < 0.01).astype(np.float32)

        self.enterContext(patch.object(engine, "_fine_frames", side_effect=frames))
        self.enterContext(patch.object(geometry, "fine_sim", side_effect=sim))
        self.addCleanup(engine.pool.shutdown)
        return engine

    def test_false_gap_is_closed_by_the_neighbouring_segment(self):
        # o trecho novo (+500) começa em 10,0 s, mas a varredura só o viu a partir de 13,8 s
        engine = self._gap_engine(lambda t: t + (100 if t < 10 - 1e-6 else 500))
        e, s = engine._shrink_gap(10.0, 13.8, Line(1.0, 100.0), Line(1.0, 500.0))
        self.assertAlmostEqual(e, 10.0)
        self.assertAlmostEqual(s, 10.0)
        # o corte pode cair no meio do buraco: os dois lados avançam até ele
        e, s = engine._shrink_gap(8.0, 13.8, Line(1.0, 100.0), Line(1.0, 500.0))
        self.assertAlmostEqual(e, 10.0, delta=1.5 / 30)
        self.assertAlmostEqual(s, e)

    def test_real_gap_stays_open(self):
        engine = self._gap_engine(lambda t: t + (100 if t < 10 - 1e-6 else 500 if t >= 13 - 1e-6 else 9000))
        e, s = engine._shrink_gap(9.5, 13.5, Line(1.0, 100.0), Line(1.0, 500.0))
        self.assertAlmostEqual(e, 10.0, delta=1.5 / 30)
        self.assertAlmostEqual(s, 13.0, delta=1.5 / 30)


if __name__ == "__main__":
    unittest.main()
