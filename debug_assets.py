from bigquery_client import bq_client
from google.cloud import bigquery

# Initialize BQ
project_id = "demo_project"

q = f"""
    SELECT resource_id, project_id, layer, type
    FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
    WHERE project_id = '{project_id}'
"""
print(f"Running query for project: {project_id}")
results = list(bq_client.client.query(q))

print(f"Found {len(results)} assets.")
for row in results:
    print(f"- {row['resource_id']} ({row['layer']})")
