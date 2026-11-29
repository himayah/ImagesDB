import threading

from imgdb.scan.walker import count_files_background, walk_drive


def _make_files(tmp_path, names):
    for name in names:
        (tmp_path / name).write_bytes(b"x")


def test_count_files_background_matches_walk_drive(tmp_path):
    _make_files(tmp_path, ["a.jpg", "b.png", "c.txt", "d.jpeg"])
    stop = threading.Event()
    updates = []
    total = count_files_background(tmp_path, stop, updates.append, interval=0.0)
    assert total == len(list(walk_drive(tmp_path))) == 3
    assert updates[-1] == 3


def test_count_files_background_stops_early(tmp_path):
    _make_files(tmp_path, ["a.jpg", "b.jpg", "c.jpg"])
    stop = threading.Event()
    stop.set()
    counted = count_files_background(tmp_path, stop, lambda n: None, interval=0.0)
    assert counted <= 1


def test_count_files_background_reports_final_count_even_when_stopped_early(tmp_path):
    """stopが立った時点でも、最後に数えた件数でon_countが必ず1回呼ばれることの確認
    (以前はstop.is_set()で即returnしており、呼び出し側のfiles_totalが古い値の
    まま更新されなくなる欠陥があった)。"""
    _make_files(tmp_path, ["a.jpg", "b.jpg", "c.jpg"])
    stop = threading.Event()
    updates = []

    def on_count(n):
        updates.append(n)
        stop.set()  # 1件目を報告した直後に中断を指示する

    counted = count_files_background(tmp_path, stop, on_count, interval=0.0)
    assert updates[-1] == counted
    assert counted >= 1
