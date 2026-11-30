from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import feature_walk
from report_dashboard import read_dashboard, write_dashboard

app=sys.argv[1]
profile=feature_walk.catalog(root/'feature-catalogs'/(app+'.json'))
profile['features']=[next(f for f in profile['features'] if f['id']=='home')]
with TemporaryDirectory() as tmp:
    file=Path(tmp)/'profile.json'
    file.write_text(json.dumps(profile))
    output=feature_walk.run(file,root/'results',provider='catalog')
