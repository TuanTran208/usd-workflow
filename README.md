
```python
import sys
sys.path.append(r"E:\MyProject\usd-workflow")
sys.path.append(r"E:\MyProject\usd-workflow\.venv\Lib\site-packages")
from src.usd_pipeline import export_maya_to_usd, config
from importlib import reload
reload(export_maya_to_usd)
reload(config)
path=r""
namespace=
export_maya_to_usd.export_asset(namespace,target_path=path, pipeline_step="animation")

```