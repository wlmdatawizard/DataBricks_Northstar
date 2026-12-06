# Databricks Northstar

## SDK reports

Run this from the project folder in PowerShell to refresh all four Databricks SDK reports in `data/object_explorer`. The runner exports the full hierarchy first, then generates the ranked, flat callable, and grouped callable reports from it. The default is 10 ranked entry points.

```powershell
.\.venv\Scripts\python.exe generate_sdk_reports.py
```

To regenerate the analysis reports from an existing hierarchy, run:

```powershell
.\.venv\Scripts\python.exe analyze_hierarchy.py data/object_explorer/databricks_sdk_hierarchy.json
```

### Sample output

**[Callable report grouped by service](data/object_explorer/databricks_sdk_hierarchy_entry_point_callables_by_service.json)**

Open `entry_points` → `WorkspaceClient` → `services` → `jobs` to browse that service's methods. Methods on the client itself are under `direct_methods`.

In each analysis report, expand `entry_points` once to see the entry-point names. Expand a named section to browse its details.

**[Ranked entry points](data/object_explorer/databricks_sdk_hierarchy_entry_points.json)**

Expand `services` to see the property names while each service's details stay folded. This abbreviated excerpt shows the Jobs service.

```json
{
  "entry_points": {
    "WorkspaceClient": {
      "services": {
        "jobs": {
          "property": "jobs",
          "class": "databricks.sdk.mixins.jobs.JobsExt"
        }
      }
    }
  }
}
```

**[Flat callable report](data/object_explorer/databricks_sdk_hierarchy_entry_point_callables.json)**

Expand `methods` to see the method labels. When several services share a method name, the label includes the service, as in `jobs.list`. Both callable reports group `parameters` into `required` and `optional` based on the signature, with SDK descriptions and Python defaults where available.

```json
{
  "entry_points": {
    "WorkspaceClient": {
      "methods": {
        "get_workspace_id": {
          "call_path": "WorkspaceClient.get_workspace_id",
          "signature": "(self) -> int",
          "defining_class": "databricks.sdk.WorkspaceClient",
          "description": "Get the workspace ID of the workspace that this client is connected to.",
          "parameters": {
            "required": {},
            "optional": {}
          }
        }
      }
    }
  }
}
```
