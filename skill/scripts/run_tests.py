"""Runs one part of the tests, so that several machines can share them: run_tests.py 2/6. Every test belongs to exactly one part."""
import sys
import unittest
from collections.abc import Iterator


def each(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from each(item)
        else:
            yield item


def main() -> int:
    part, parts = (int(number) for number in (sys.argv[1] if len(sys.argv) > 1 else "1/1").split("/"))
    if not 1 <= part <= parts:
        raise SystemExit("usage: run_tests.py PART/PARTS, for example 2/6")
    tests = sorted(each(unittest.defaultTestLoader.discover(".")), key=lambda test: test.id())
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(tests[part - 1::parts]))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
