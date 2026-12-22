# pos97.py FILE: the ended row swept as H_ROW says (and under H_PREFIX), the positive control H1 asks for
import sys
p = sys.argv[1]; s = open(p, encoding="utf-8").read()
old = '        with self.subTest(sweeper="once the owner has ended"):\n            removed, failed = sweep("as it is")\n'
assert s.count(old) == 1
s = s.replace(old, '        with self.subTest(sweeper="once the owner has ended"):\n'
              '            removed, failed = sweep(os.environ.get("H_ROW", "as it is"), tuple(os.environ.get("H_PREFIX", "").split()))\n')
open(p, "w", encoding="utf-8").write(s)
