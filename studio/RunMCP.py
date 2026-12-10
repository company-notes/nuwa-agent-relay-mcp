import os
import sys

from src.CLI import main
from src.FrozenStdioRelay import FrozenStdioRelay

if sys.argv[1:] == [FrozenStdioRelay.CHILD_ARGUMENT]:
    sys.argv.pop()
    main()
elif os.name == "nt" and getattr(sys, "frozen", False) and sys.argv[1:] in ([], ["run"]):
    raise SystemExit(FrozenStdioRelay.run([sys.executable, FrozenStdioRelay.CHILD_ARGUMENT]))
else:
    main()
