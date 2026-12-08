"""``python -m flocks.doctor``: normally answered by flocks/doctor/bootstrap.py
while the package imports; this is what runs when it was not."""

import sys

from flocks.doctor import runner

raise SystemExit(runner.main(sys.argv[1:]))
