"""Run all tests the way a change to her own code is tested: installed files only, inside the fence.

A test that needs bench/, docs/ or scripts/, or something the fence forbids, passes in a checkout
and then refuses every change she makes."""
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mac import broker, fence, links, manager


def main():
    with tempfile.TemporaryDirectory(prefix='installed-') as folder:
        base = Path(folder).resolve()
        for rel in manager.contents(ROOT):
            target = base / 'files' / rel
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, target)
        with broker.workdir(base) as work:
            ok, passed, failed, output = broker.run_tests(
                fence, base / 'files', work, lambda: False, node=links.NODE)
    print(f'{passed} passed, {failed} failed')
    if not ok:
        print(output)
    return not ok


if __name__ == '__main__':
    raise SystemExit(main())
