import pandas as pd
import io
import re
import json
from datetime import datetime, date
from typing import List, Dict, Optional, Any, Union
from fastapi import UploadFile, HTTPException
from google.cloud import bigquery
from google.oauth2 import service_account
from bigquery_client import bq_client

class IngestionService:
    """
    Service to handle data ingestion from various sources (CSV, BigQuery, etc.)
    into the project's Source Layer.
    """

    @staticmethod
    def sanitize_header(header: str) -> str:
        """
        Sanitizes a column header:
        1. Strips whitespace (leading/trailing).
        2. Replaces non-alphanumeric characters with underscores.
        3. Collapses multiple underscores.
        4. Lowercases (optional, but good for BQ).
        """
        if not header:
            return "col_" + str(uuid.uuid4())[:4] # Fallback for empty header
        
        # 1. Strip
        clean = header.strip()
        
        # 2. Replace non-alphanum with _
        clean = re.sub(r'[^a-zA-Z0-9]', '_', clean)
        
        # 3. Collapse underscores
        clean = re.sub(r'_+', '_', clean).strip('_')
        
        # 4. Ensure it doesn't start with a number (BQ rule)
        if clean and clean[0].isdigit():
            clean = "_" + clean
            
        return clean.lower() if clean else "col_unknown"

    @staticmethod
    async def handle_csv_preview(file: UploadFile) -> Dict[str, Any]:
        """
        Reads a CSV file, sanitizes headers, validates, and returns schema + preview.
        """
        contents = await file.read()
        try:
            df = pd.read_csv(io.BytesIO(contents))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid CSV: {str(e)}")

        # Sanitize Headers and Track Original
        original_cols = df.columns.tolist()
        sanitized_cols = [IngestionService.sanitize_header(c) for c in original_cols]
        
        # Dedupe logic
        seen = {}
        final_cols = []
        for c in sanitized_cols:
            if c in seen:
                seen[c] += 1
                final_cols.append(f"{c}_{seen[c]}")
            else:
                seen[c] = 0
                final_cols.append(c)
        
        # Schema with Original Name mapping
        type_map = {
            'int64': 'INTEGER', 'int32': 'INTEGER', 'int16': 'INTEGER', 'int8': 'INTEGER',
            'float64': 'FLOAT', 'float32': 'FLOAT',
            'bool': 'BOOLEAN',
            'datetime64[ns]': 'TIMESTAMP',
            'object': 'STRING'
        }

        schema = []
        for idx, col in enumerate(df.columns): # Iterate using original dataframe to get types
            bq_type = type_map.get(str(df.dtypes[col]), 'STRING')
            schema.append({
                "name": final_cols[idx], 
                "original_name": col,
                "type": bq_type
            })

        # Preview Data (top 5) using sanitized columns for display consistency if desired
        # But maybe better to show original in preview? 
        # Detailed requirement: "rename input columns". 
        # Let's return preview with ORIGINAL columns so user can see what they are mapping from.
        preview_rows = df.head(5).astype(str).to_dict(orient='records')

        return {
            "filename": file.filename,
            "schema": schema,
            "preview": preview_rows
        }

    @staticmethod
    async def handle_csv_ingest(
        project_id: str,
        file: Union[UploadFile, bytes],
        table_name: str,
        schema_list: List[Dict[str, str]]
    ) -> Dict[str, Any]:
        """
        Ingests CSV data into BQ Source Layer.
        Supports Column Renaming via 'original_name' in schema_list.
        """
        # Read content
        if hasattr(file, 'read'):
            contents = await file.read()
        else:
            contents = file
            
        try:
            df = pd.read_csv(io.BytesIO(contents))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid CSV: {str(e)}")

        # Application of Renaming
        # schema_list contains: { "name": "target_col", "original_name": "source_header", "type": "..." }
        
        # 1. Map columns using original_name
        rename_map = {}
        target_schema = {} # name -> type
        
        for col_def in schema_list:
            if "original_name" in col_def:
                rename_map[col_def["original_name"]] = col_def["name"]
            target_schema[col_def["name"]] = col_def["type"]
            
        # Rename columns in DF
        df.rename(columns=rename_map, inplace=True)
        
        # 2. Filter to only desired columns (those in the target schema)
        valid_cols = [c for c in target_schema.keys() if c in df.columns]
        df = df[valid_cols]

        # 3. Type Coercion
        for col_name, col_type in target_schema.items():
            if col_name in df.columns:
                try:
                    if col_type == "DATE":
                         df[col_name] = pd.to_datetime(df[col_name], errors='coerce').dt.strftime('%Y-%m-%d')
                    elif col_type in ["TIMESTAMP", "DATETIME"]:
                         df[col_name] = pd.to_datetime(df[col_name], errors='coerce').apply(
                             lambda x: x.isoformat() if pd.notnull(x) else None
                         )
                except Exception as e:
                    print(f"Warning: Type coercion failed for {col_name}: {e}")

        # Prepare Records
        records = df.where(pd.notnull(df), None).to_dict(orient='records')

        # BQ Load logic
        safe_project_id = project_id.replace("-", "_")
        dataset_id = f"v3_proj_{safe_project_id}_source"
        bq_client.create_dataset_if_not_exists(dataset_id)
        table_id = f"{bq_client.client.project}.{dataset_id}.{table_name}"

        bq_schema = [bigquery.SchemaField(col["name"], col["type"]) for col in schema_list]
        
        job_config = bigquery.LoadJobConfig(
            schema=bq_schema,
            write_disposition="WRITE_TRUNCATE"
        )

        try:
            job = bq_client.client.load_table_from_json(records, table_id, job_config=job_config)
            job.result()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"BigQuery Load Failed: {str(e)}")

        IngestionService._register_resource(project_id, table_name, table_id, "source", "SOURCE")
        
        return {"status": "success", "table": table_id}

    @staticmethod
    async def handle_parquet_preview(file: UploadFile) -> Dict[str, Any]:
        """
        Reads a Parquet file, returns schema + preview.
        """
        contents = await file.read()
        try:
            df = pd.read_parquet(io.BytesIO(contents))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid Parquet: {str(e)}")

        # Similar logic to CSV preview
        type_map = {
            'int64': 'INTEGER', 'int32': 'INTEGER', 'int16': 'INTEGER', 'int8': 'INTEGER',
            'float64': 'FLOAT', 'float32': 'FLOAT',
            'bool': 'BOOLEAN',
            'datetime64[ns]': 'TIMESTAMP',
            'object': 'STRING'
        }

        schema = []
        for col in df.columns:
            # For Parquet, we usually trust the internal file names as default
            # But we can still allow renaming
            bq_type = type_map.get(str(df.dtypes[col]), 'STRING')
            # Sanitize just in case? Parquet usually has better names but not always safe for BQ
            safe_name = IngestionService.sanitize_header(col) 
            schema.append({
                "name": safe_name,
                "original_name": col,
                "type": bq_type
            })

        preview_rows = df.head(5).astype(str).to_dict(orient='records')

        return {
            "filename": file.filename,
            "schema": schema,
            "preview": preview_rows
        }

    @staticmethod
    async def handle_parquet_ingest(
        project_id: str,
        file: Union[UploadFile, bytes],
        table_name: str,
        schema_list: List[Dict[str, str]]
    ) -> Dict[str, Any]:
        """
        Ingests Parquet data into BQ Source Layer.
        """
        if hasattr(file, 'read'):
            contents = await file.read()
            file_to_read = io.BytesIO(contents)
        else:
            file_to_read = io.BytesIO(file)
            
        try:
            df = pd.read_parquet(file_to_read)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid Parquet: {str(e)}")

        # Reuse same renaming and type coercion logic as CSV
        # Ideally this code should be refactored into a shared internal method
        # but for speed we duplicate the small logic block
        
        rename_map = {}
        target_schema = {}
        
        for col_def in schema_list:
            if "original_name" in col_def:
                rename_map[col_def["original_name"]] = col_def["name"]
            target_schema[col_def["name"]] = col_def["type"]
            
        df.rename(columns=rename_map, inplace=True)
        valid_cols = [c for c in target_schema.keys() if c in df.columns]
        df = df[valid_cols]

        # 3. Type Coercion - skipped for load_table_from_dataframe as it handles types natively
        # But we might need to ensure consistency with schema if provided.
        # For now, we trust load_table_from_dataframe to handle timestamps correctly.

        # records = df.where(pd.notnull(df), None).to_dict(orient='records') # Removed

        safe_project_id = project_id.replace("-", "_")
        dataset_id = f"v3_proj_{safe_project_id}_source"
        bq_client.create_dataset_if_not_exists(dataset_id)
        table_id = f"{bq_client.client.project}.{dataset_id}.{table_name}"

        bq_schema = [bigquery.SchemaField(col["name"], col["type"]) for col in schema_list]
        
        # Use load_table_from_dataframe which uses Parquet/Arrow under the hood for efficiency
        job_config = bigquery.LoadJobConfig(schema=bq_schema, write_disposition="WRITE_TRUNCATE")

        try:
            job = bq_client.client.load_table_from_dataframe(df, table_id, job_config=job_config)
            job.result()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"BigQuery Load Failed: {str(e)}")

        IngestionService._register_resource(project_id, table_name, table_id, "source", "SOURCE")
        
        return {"status": "success", "table": table_id}

    @staticmethod
    def _register_resource(project_id, resource_id, bq_uri, layer, type_):
        rows = [{
            "resource_id": resource_id,
            "project_id": project_id,
            "layer": layer,
            "type": type_,
            "bq_uri": bq_uri,
            "created_at": datetime.utcnow().isoformat()
        }]
        table_ref = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources"
        try:
            res_conf = bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
            bq_client.client.load_table_from_json(rows, table_ref, job_config=res_conf).result()
        except Exception as e:
            print(f"Warning: Failed to register resource: {e}")

    # --- External BigQuery Methods ---

    @staticmethod
    def get_external_client(key_info: dict) -> bigquery.Client:

        """Returns a BQ client authenticated with the provided service account key dict."""
        try:
            credentials = service_account.Credentials.from_service_account_info(key_info)
            # scope? default is usually fine for BQ
            return bigquery.Client(credentials=credentials, project=credentials.project_id)
        except Exception as e:
             raise HTTPException(status_code=400, detail=f"Invalid Service Account Key: {str(e)}")

    @staticmethod
    def list_external_datasets(key_info: dict) -> List[str]:
        client = IngestionService.get_external_client(key_info)
        return [d.dataset_id for d in client.list_datasets()]

    @staticmethod
    def list_external_tables(key_info: dict, dataset_id: str) -> List[str]:
        client = IngestionService.get_external_client(key_info)
        dataset_ref = client.dataset(dataset_id)
        return [t.table_id for t in client.list_tables(dataset_ref)]

    @staticmethod
    def import_external_table(
        project_id: str,
        key_info: dict,
        source_dataset: str,
        source_table: str,
        target_table_name: str
    ):
        """
        Imports a table from an external project to our Source layer.
        Strategy: 
        1. Use External Client to READ/EXPORT? 
           - Cross-project copy requires permission on both. 
           - The Service Account provided needs write access to OUR dataset? 
           - Or OUR Service Account needs read access to THEIR dataset?
           - Usually user gives us a key that has READ access to THEIR data.
           - But that key CANNOT write to our project unless added to IAM.
           
        Alternative:
        1. Read data into memory (Pandas) using External Client. (Slow for big data).
        2. Create Transfer Job? (Complex).
        3. Use BQ Storage API to stream?
        
        Simplest robust way for "prototype":
        - Use External Client to export to GCS? No.
        - Use `client.list_rows(..., max_results=...)` -> dataframe -> Load to Our BQ.
        - LIMIT this to e.g. 50k - 100k rows for now or warn user.
        - OR: If the user grants our Service Account email access, we can copy directly. 
        - BUT the requirement says "ask user to upload JSON credential file".
        
        Let's try the Pandas Memory approach for < 100MB tables. 
        If too big, fail.
        """
        # 1. External Client to Read
        ext_client = IngestionService.get_external_client(key_info)
        src_ref = f"{ext_client.project}.{source_dataset}.{source_table}"
        
        try:
            # Check size?
            table = ext_client.get_table(src_ref)
            if table.num_bytes > 500 * 1024 * 1024: # 500MB limit
                 raise HTTPException(status_code=400, detail="Table too large (>500MB) for direct import. Please filter or use GCS staging.")
            
            # Download to DF
            df = ext_client.list_rows(table).to_dataframe()
            
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to read external table: {str(e)}")
            
        # 2. Convert types for JSON load compatibility (similar to CSV ingest)
        # Pandas BQ -> Pandas local -> JSON
        # Timestamps might need help
        for col in df.columns:
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = df[col].apply(lambda x: x.isoformat() if pd.notnull(x) else None)
            elif pd.api.types.is_object_dtype(df[col]):
                 # Basic string conversion
                 df[col] = df[col].astype(str).replace({'nan': None, 'None': None})

        records = df.where(pd.notnull(df), None).to_dict(orient='records')
        
        # 3. Load to Internal BQ
        # Similar logic to CSV ingest
        safe_project_id = project_id.replace("-", "_")
        dataset_id = f"v3_proj_{safe_project_id}_source"
        bq_client.create_dataset_if_not_exists(dataset_id)
        target_id = f"{bq_client.client.project}.{dataset_id}.{target_table_name}"
        
        # Schema? Auto-detect from Pandas or fetch from external?
        # Let's map external schema to our schema field
        # Simplified: Auto-detect (LoadJobConfig default)
        job_config = bigquery.LoadJobConfig(
            write_disposition="WRITE_TRUNCATE",
            autodetect=True 
        )
        
        try:
             job = bq_client.client.load_table_from_json(records, target_id, job_config=job_config)
             job.result()
        except Exception as e:
             raise HTTPException(status_code=500, detail=f"Failed to load into internal project: {str(e)}")
             
        IngestionService._register_resource(project_id, target_table_name, target_id, "source", "SOURCE")
        
        return {"status": "success", "table": target_id}

    @staticmethod
    def get_table_preview(project_id: str, table_id: str) -> Dict[str, Any]:
        """
        Fetches metadata (schema) and preview rows for a given BQ table.
        """
        try:
            table = bq_client.client.get_table(table_id)
        except Exception as e:
            raise HTTPException(status_code=404, detail=f"Table not found: {str(e)}")

        # Schema
        schema = []
        for field in table.schema:
            schema.append({
                "name": field.name,
                "type": field.field_type,
                "mode": field.mode,
                "description": field.description
            })

        # Preview Rows (limit 10)
        try:
            rows = bq_client.client.list_rows(table, max_results=10)
            preview = [dict(row) for row in rows]
            
            # Serialize special types
            clean_preview = []
            for row in preview:
                clean_row = {}
                for k, v in row.items():
                    if isinstance(v, (datetime, date)):
                        clean_row[k] = v.isoformat()
                    else:
                        clean_row[k] = str(v) if v is not None else None
                clean_preview.append(clean_row)
                
        except Exception as e:
            print(f"Preview fetch failed: {e}")
            clean_preview = [] # Return empty preview on data error, but schema is still useful

        return {
            "table_id": table_id,
            "schema": schema,
            "preview": clean_preview,
            "row_count": table.num_rows,
            "size_bytes": table.num_bytes
        }
