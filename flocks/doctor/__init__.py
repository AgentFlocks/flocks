"""``flocks doctor``: check an installation and repair it, batch by batch.

The command has to work when the service is down and when the Python
environment itself is incomplete (an upgrade that stopped half way), so this
package imports the standard library only.  A check that can say more with a
runtime helper asks for it inside the check and goes without it when the
import fails.

Checks read; they never write, lock, start or stop anything.  Every change is
an :class:`~flocks.doctor.model.Operation` of a
:class:`~flocks.doctor.model.Batch`, shown in full and run only after the
person at the terminal approved that batch (once per batch, not once per file).
"""
