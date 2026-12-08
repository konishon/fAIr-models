# Roof annotator

From `roof-type/`, run these in separate terminals (restart both after updates):

```sh
.tiles-env/bin/python annotation/simple/server.py --port 8780
.annot-env/bin/python annotation/simple/suggest.py --port 8781
```

Open http://127.0.0.1:8780/ and select a roof part.

Checks:

```sh
.tiles-env/bin/python annotation/simple/server.py --selftest
```
