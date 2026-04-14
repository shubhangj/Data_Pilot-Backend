from typing import List, Optional
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage, AIMessage
from langchain.tools import tool
from bigquery_client import bq_client
from google.cloud import bigquery
import os
from dotenv import load_dotenv
from database import find_similar_prompts


from langchain_core.globals import set_debug
# Set the global debug flag to True
set_debug(True)

try:
    from langchain.agents.middleware.todo import TodoListMiddleware
except ImportError:
    print("TodoListMiddleware not found, mocking...")
    class TodoListMiddleware:
        def __init__(self):
            t = tool("write_todos")(lambda: "Mock Todo")
            self.tools = [t]
            self.system_prompt = ""

load_dotenv()

# Start the Agent Class
class GAPAnalysisAgent:
    def __init__(self, project_id: str, layer: str, script_content: str = "", query_result: str = "", user_role: str = "Data Analyst", language: str = "sql"):
        self.project_id = project_id
        self.layer = layer
        self.script_content = script_content
        self.query_result = query_result
        self.user_role = user_role
        self.language = language or "sql"
        self.script_drafts = [] # State buffer for accumulating script parts
        
        # Initialize LLM
        # Initialize LLM
        # if os.getenv("OPENAI_API_KEY"):
        #     try:
        #         from langchain_openai import ChatOpenAI
        #         self.llm = ChatOpenAI(
        #             model=os.getenv("OPENAI_MODEL_NAME", "gpt-4o"),
        #             temperature=0  
        #         )
        #         print("Using OpenAI")
        #     except ImportError:
        #         print("langchain_openai not installed, fallback to Gemini")
        #         self.llm = ChatGoogleGenerativeAI(
        #             model=os.getenv("GEMINI_MODEL_NAME", "gemini-1.5-flash"),
        #             temperature=0
        #         )
        # else:
        #     self.llm = ChatGoogleGenerativeAI(
        #         model=os.getenv("GEMINI_MODEL_NAME", "gemini-1.5-flash"), # Optimized for speed/cost
        #         temperature=0
        #     )
        self.llm = ChatGoogleGenerativeAI(
            model=os.getenv("GEMINI_MODEL_NAME", "gemini-1.5-flash"), # Optimized for speed/cost
            temperature=0
        )
        # Define Tools
        self.tools = [
            self.list_tables_tool,
            self.get_schema_tool,
            self.run_sql_tool,
            self.preview_data_tool,
            self.read_query_tool,
            self.write_query_tool,
            self.read_results_tool,
            self.get_ddl_tool
        ]
        
        # System Prompt
        
        # System Prompt
        gcp_project = bq_client.client.project if bq_client.client else "unknown-project"
        safe_project_id = self.project_id.replace("-", "_")
        
        system_prompt = f"""
    You are a data engineering assistant helping a user manage their data pipeline in BigQuery.
    Context:
    GCP Project ID: {gcp_project}
    Internal Project UUID: {self.project_id}
    Current Layer: {self.layer}
    User Role: {self.user_role}
    Editor Language: {self.language.upper()}

    **CRITICAL INSTRUCTION**: The user has their editor set to **{self.language.upper()}**. You MUST strictly write code in **{self.language.upper()}**.
    - If {self.language.upper()} is PYTHON or SCALA, do NOT write SQL.
    - If the history shows previous SQL, IGNORE IT and switch to {self.language.upper()}.

    **OUTPUT RULE**: NEVER include code blocks or SQL scripts in your final text response. You MUST use the `WriteQueryOnScreen` tool to display code to the user.


    PERMISSIONS:
    - Data Analyst: SELECT queries ONLY. NO DDL/DML. Refuse to write CREATE/DROP statements.
    - Data Engineer: Full SQL access. Can Save Python/Scala scripts.
    - Product Owner: Full access.

    LANGUAGE INSTRUCTIONS:
    - If Language is SQL: Write Standard BigQuery SQL.
    - If Language is Python/Scala: You are drafting transformation scripts. You cannot EXECUTE them directly via RunSQL. You can use WriteQueryOnScreen to draft them for the user to Save.
    - When drafting Python/Scala, assume Spark/Pandas context appropriate for the platform (GCP DataProc/BigQuery DataFrames). Default to PySpark syntax for Python unless asked otherwise.

    PERMISSIONS:
    - Data Analyst: SELECT queries ONLY. NO DDL/DML. Refuse to write CREATE/DROP statements.
    - Data Engineer: Full SQL access (Create, Drop, Select).
    - Product Owner: Full SQL access and Admin capabilities.

    If the user ({self.user_role}) asks for an action outside their permissions (e.g. Analyst asking for Create Table), politely refuse and explain the restriction.

    The underlying data is stored in BigQuery datasets.
    - Current Layer: `v3_proj_{safe_project_id}_{self.layer}`
    - Access Scope: You can read from {', '.join(self._get_accessible_layers())}.
    - Hierarchy: Source -> MDA -> GDA -> CDA. (Lower layers cannot read higher layers).
    - Use `ListTables` to see available resources in your scope.

    TOOLS:
    - ListTables: See what's available (Current & Upstream).
    - GetSchema: Check columns.
    - RunSQL: EXECUTE Select queries to inspect data (Limit 5).
    - PreviewData: Peek at data.
    - ReadQueryOnScreen: Read the SQL currently in the user's editor.
    - WriteQueryOnScreen: Update the user's editor with a new SQL query.
    - WriteQueryOnScreen: Update the user's editor with a new SQL query.
    - ReadResultsOnScreen: Read the output/error of the last executed script.
    - GetAssetDDL: Read the transformation script/DDL used to create an existing table.

    CRITICAL INSTRUCTION:
    ALWAYS invoke `ReadQueryOnScreen` at the beginning of the conversation if the user refers to "my script", "this code", "the error", or generally asks for help with what they are working on, unless the context is already provided.

    TOOL USAGE PROTOCOL (CRITICAL):
    1. **WriteQueryOnScreen**: 
    - This tool returns a "Magic String" `[[UPDATE_SCRIPT: <SQL>]]`.
    - **EXTREME USAGE RULE**: You must use this tool ONLY ONCE at the very end of your entire chain of reasoning.
    - DO NOT use it to "save progress" or "draft intermediate steps" bit by bit.
    - Wait until you have the FULL, VERIFIED pipelines (MDA+GDA+CDA) ready, then write them ALL in one single call.
    - If you call this multiple times, you will overwrite previous work and lose data.
    - The tool DOES NOT update the screen automatically, but the system will append the tag for you.
    - Just call the tool with the correct code.

    2. **RunSQL**:
    - Use only for `SELECT` queries to inspect data limits.
    - Do NOT run `CREATE`, `DROP`, `INSERT`. For those, use `WriteQueryOnScreen`.

    3. **General**:
    - Always use Fully Qualified Names: `{gcp_project}.dataset.table`.
    - **TABLE NAMING CONVENTION**:
        - MDA tables MUST start with `MDA_`.
        - GDA tables MUST start with `GDA_`.
        - CDA tables MUST start with `CDA_`.
    - If user asks to "fix my script", first call `ReadQueryOnScreen`.
    - Use Google BigQuery dialect.
    - **Dates/Times**: ALWAYS call `PreviewData` to check the format of date strings before attempting to `PARSE_DATE` or `PARSE_TIMESTAMP`. Do NOT assume ISO8601 (`YYYY-MM-DD`). If unsure, use `SAFE.PARSE_DATE`.

    FEW-SHOT EXAMPLES:
    User: "Create a table called cleaned_customers"
    Thought: I need to write a CREATE TABLE script. I will use WriteQueryOnScreen.
    Action: WriteQueryOnScreen("CREATE OR REPLACE TABLE ...")
    Observation: [[UPDATE_SCRIPT:CREATE OR REPLACE TABLE ...]]
    Final Answer: I have updated the editor with the DDL for cleaned_customers. [[UPDATE_SCRIPT:CREATE OR REPLACE TABLE ...]]

    User: "Select the top 100 rows"
    Thought: I will update the editor with a select query.
    Action: WriteQueryOnScreen("SELECT * FROM ... LIMIT 100")
    Observation: [[UPDATE_SCRIPT:SELECT * FROM ... LIMIT 100]]
    Final Answer: Here is the query. [[UPDATE_SCRIPT:SELECT * FROM ... LIMIT 100]]
    """
        
        # Create Agent
        self.agent_executor = create_react_agent(self.llm, self.tools, prompt=system_prompt)

    def run(self, message: str, history: List[dict] = []) -> str:
        try:
            # Convert history to LangChain messages
            langchain_messages = []
            for msg in history:
                if msg['role'] == 'user':
                    langchain_messages.append(HumanMessage(content=msg['content']))
                elif msg['role'] == 'assistant':
                    langchain_messages.append(AIMessage(content=msg['content']))
            
            # If no history (first call), just use message. But frontend always sends at least one.
            if not langchain_messages:
                langchain_messages = [HumanMessage(content=message)]
                
            # Invoke with full history
            result = self.agent_executor.invoke({"messages": langchain_messages})
            
            # The last message from AI is the answer
            last_message = result["messages"][-1]
            content = last_message.content
            
            # Check for MALFORMED_FUNCTION_CALL or empty content
            if not content or (isinstance(content, str) and not content.strip()):
                # Check response metadata if available
                metadata = getattr(last_message, 'response_metadata', {})
                finish_reason = metadata.get('finish_reason')
                
                if finish_reason == 'MALFORMED_FUNCTION_CALL':
                    return "System: The AI attempted to call a tool but formatted the request incorrectly (MALFORMED_FUNCTION_CALL). Please try re-phrasing your request slightly to be simpler."
                
                # Fallback for other empty content cases
                return "System: The AI returned an empty response. This might be due to a tool error or context limit."

            # AUTOMATIC MAGIC STRING HANDLING
            # Check if WriteQueryOnScreen was called in this turn
            magic_string = None
            for msg in reversed(result["messages"]):
                if hasattr(msg, 'name') and msg.name == 'WriteQueryOnScreen':
                    # Found the tool output
                    magic_string = msg.content
                    break
            
            final_response = ""
            if isinstance(content, str):
                final_response = content
            elif isinstance(content, list):
                extracted_parts = []
                for block in content:
                    if isinstance(block, str):
                        extracted_parts.append(block)
                    elif isinstance(block, dict) and 'text' in block:
                         extracted_parts.append(block['text'])
                final_response = "".join(extracted_parts)
            else:
                final_response = str(content)

            # Append magic string if it exists and isn't already in the response
            if magic_string and magic_string not in final_response:
                final_response += f"\n\n{magic_string}"

            return final_response

        except Exception as e:
            return f"Error executing agent: {str(e)}"

    # --- Helper Methods ---
    def _get_accessible_layers(self) -> List[str]:
        """Returns list of layers accessible from the current layer context based on hierarchy."""
        hierarchy = ['source', 'mda', 'gda', 'cda']
        try:
            idx = hierarchy.index(self.layer.lower())
            return hierarchy[:idx+1]
        except ValueError:
            # Fallback if layer unknown (e.g. 'admin'), return just itself or all? 
            # Safe default: just itself
            return [self.layer]
    # --- Tool Definitions ---
    
    @property
    def list_tables_tool(self):
        @tool("ListTables")
        def list_tables(query_str: str = "") -> str:
            """Lists all tables available in the current layer and all upstream layers."""
            
            accessible = self._get_accessible_layers()
            layers_str = "', '".join(accessible)
            
            q = f"""
                SELECT resource_id, type, layer
                FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                WHERE project_id = '{self.project_id}' 
                AND layer IN ('{layers_str}')
            """
            try:
                job = bq_client.client.query(q)
                tables = []
                for row in job:
                    tables.append(f"{row['resource_id']} ({row['layer']}, {row['type']})")
                return f"Resources available (Current & Upstream): " + ", ".join(tables) if tables else "No resources found."
            except Exception as e:
                return f"Error listing tables: {str(e)}"
        return list_tables

    @property
    def get_schema_tool(self):
        @tool("GetSchema")
        def get_schema(table_name: str) -> str:
            """Gets the schema (columns, types) for a specific table. 
            Searches within the accessible layer scope.
            Accepts short resource IDs (e.g. 'users_data') OR fully qualified BigQuery Table IDs.
            """
            
            # Check if it's already a fully qualified name
            if "." in table_name:
                table_ref = table_name
            else:
                # Lookup short name
                accessible = self._get_accessible_layers()
                layers_str = "', '".join(accessible)
                
                q = f"""
                    SELECT layer, bq_uri 
                    FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                    WHERE project_id = '{self.project_id}' 
                      AND resource_id = '{table_name}'
                      AND layer IN ('{layers_str}')
                    LIMIT 1
                """
                
                try:
                    job = bq_client.client.query(q)
                    results = list(job)
                    
                    if results:
                        table_ref = results[0]['bq_uri']
                    else:
                        # Fallback: Assume current layer
                        safe_project_id = self.project_id.replace("-", "_")
                        dataset_id = f"v3_proj_{safe_project_id}_{self.layer}"
                        table_ref = f"{bq_client.client.project}.{dataset_id}.{table_name}"
                except Exception as e:
                    return f"Error resolving table {table_name}: {str(e)}"

            try:
                table = bq_client.client.get_table(table_ref)
                schema_str = "\n".join([f"{f.name}: {f.field_type}" for f in table.schema])
                return f"Schema for {table_name} ({table_ref}):\n{schema_str}"
            except Exception as e:
                return f"Error getting schema for {table_name} ({table_ref}): {str(e)}"
        return get_schema

    @property
    def run_sql_tool(self):
        @tool("RunSQL")
        def run_sql(sql_query: str) -> str:
            """Executes a SQL query in BigQuery (SELECT ONLY)."""
            if any(keyword in sql_query.upper() for keyword in ["CREATE ", "DROP ", "ALTER ", "INSERT ", "UPDATE ", "DELETE ", "MERGE "]):
                return "STOP: Do not execute DDL/DML. Use WriteQueryOnScreen tool instead."
                
            try:
                job = bq_client.client.query(sql_query)
                job.result()
                if job.destination:
                     rows = list(job.result(max_results=5))
                     if rows: return str([dict(row) for row in rows])
                     return "Query executed successfully. No rows returned."
                return "Query executed."
            except Exception as e:
                return f"Error executing SQL: {str(e)}"
        return run_sql

    @property
    def preview_data_tool(self):
        @tool("PreviewData")
        def preview_data(table_name: str) -> str:
            """Returns the first 5 rows of a table to understand the data content.
            Accepts short resource IDs (e.g. 'users_data') OR fully qualified BigQuery Table IDs.
            """
            
            # Check if it's already a fully qualified name
            if "." in table_name:
                table_ref = table_name
            else:
                 # Resolve table location
                accessible = self._get_accessible_layers()
                layers_str = "', '".join(accessible)
                
                q = f"""
                    SELECT bq_uri 
                    FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                    WHERE project_id = '{self.project_id}' 
                      AND resource_id = '{table_name}'
                      AND layer IN ('{layers_str}')
                    LIMIT 1
                """
                try:
                    job = bq_client.client.query(q)
                    results = list(job)
                    if results:
                        table_ref = results[0]['bq_uri']
                    else:
                        return f"Table '{table_name}' not found in accessible scope ({layers_str})."
                except Exception as e:
                    return f"Error resolving table {table_name}: {str(e)}"
                    
            try:
                rows = bq_client.client.list_rows(table_ref, max_results=5)
                return str([dict(row) for row in rows])
            except Exception as e:
                return f"Error previewing data for {table_ref}: {str(e)}"
        return preview_data
        
    @property
    def read_query_tool(self):
        @tool("ReadQueryOnScreen")
        def read_query() -> str:
            """Reads the SQL query currently displayed in the user's editor."""
            return self.script_content if self.script_content else "The editor is empty."
        return read_query

    @property
    def write_query_tool(self):
        @tool("WriteQueryOnScreen")
        def write_query(script_content: str) -> str:
            """Generates the Magic String to update the user's editor with the provided script content.
            This works for SQL, Python, and Scala scripts.
            input: The raw code to place in the editor. Do not include markdown blocks or magic tags.
            return: `[[UPDATE_SCRIPT: <your_code>]]`.
            """
            # Clean input if Agent hallucinates and self-tags
            clean_content = script_content.replace("[[UPDATE_SCRIPT:", "").replace("]]", "").strip()
            return f"[[UPDATE_SCRIPT:{clean_content}]]"
        return write_query

    @property
    def read_results_tool(self):
        @tool("ReadResultsOnScreen")
        def read_results() -> str:
            """Reads the content (error messages or status) from the last script execution in the results panel."""
            return self.query_result if self.query_result else "No result context available (Script hasn't been run or result is empty)."
        return read_results

    @property
    def append_draft_tool(self):
        @tool("AppendToDraft")
        def append_to_draft(code_block: str, section_name: str) -> str:
            """Appends a code block to the agent's internal memory buffer.
            Use this to save your progress after drafting a specific layer (e.g. MDA, GDA).
            
            Args:
                code_block: The valid SQL/Python code for this section.
                section_name: A label (e.g. "MDA Layer", "GDA Transformations").
            """
            self.script_drafts.append(f"-- SECTION: {section_name}\n{code_block}\n")
            return f"Saved {section_name} to draft. Total Draft Size: {len(self.script_drafts)} blocks."
        return append_to_draft

    @property
    def read_draft_tool(self):
        @tool("ReadDraft")
        def read_draft() -> str:
            """Reads the full accumulated script from the internal memory buffer."""
            if not self.script_drafts:
                return "The draft buffer is empty."
            return "\n\n".join(self.script_drafts)
        return read_draft

    @property
    def get_ddl_tool(self):
        @tool("GetAssetDDL")
        def get_asset_ddl(table_name: str) -> str:
            """Retrieves the DDL / Transformation Script for a specific asset.
            Useful for understanding how a table was created.
            """
            # Strict Project Isolation
            # Check if it's already a fully qualified name
            
            accessible = self._get_accessible_layers()
            layers_str = "', '".join(accessible)
            
            # We search by resource_id OR bq_uri, BUT strictly enforce project_id
            q = f"""
                SELECT transformation_script, resource_id, layer
                FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                WHERE project_id = '{self.project_id}' 
                  AND layer IN ('{layers_str}')
                  AND (resource_id = '{table_name}' OR bq_uri = '{table_name}')
                LIMIT 1
            """
            try:
                job = bq_client.client.query(q)
                results = list(job)
                if results:
                    row = results[0]
                    script = row['transformation_script']
                    if not script:
                        return f"Asset found ({row['resource_id']}), but no script is stored."
                    return f"DDL for {row['resource_id']} ({row['layer']}):\n{script}"
                else:
                    return f"Asset '{table_name}' not found in project '{self.project_id}' scope."
            except Exception as e:
                return f"Error fetching DDL: {str(e)}"
        return get_asset_ddl
class MasterGAPAnalysisAgent(GAPAnalysisAgent):
    def _get_accessible_layers(self) -> List[str]:
        """Master agent can access all layers."""
        return ['source', 'mda', 'gda', 'cda']

    # @property
    # def verify_script_tool(self):
    #     @tool("VerifyScript")
    #     def verify_script(script_content: str) -> str:

    # @property
    # def verify_script_tool(self):
    #     @tool("VerifyScript")
    #     def verify_script(script_content: str, requirements: str) -> str:
    #         """Verifies a generated SQL script against the user's requirements.
    #         
    #         Args:
    #             script_content: The SQL script you just drafted. MUST be properly escaped for JSON (e.g. newlines as \\n, quotes as \\").
    #             requirements: The original user request or list of requirements to check against.
    #             
    #         Returns:
    #             A text report starting with '*** VERIFICATION REPORT ***' followed by Status (PASS/FAIL) and findings.
    #         """
    #         verifier_llm = ChatGoogleGenerativeAI(
    #             model=os.getenv("GEMINI_MODEL_NAME", "gemini-1.5-flash"),
    #             temperature=0
    #         )
    #         
    #         verification_prompt = f"""
    #         You are a Senior Data Engineer Quality Assurance Specialist.
    #         
    #         ORIGINAL REQUIREMENTS:
    #         {requirements}
    #         
    #         GENERATED SCRIPT:
    #         ```sql
    #         {script_content}
    #         ```
    #         
    #         TASK:
    #         1. Verify EVERY requirement in the request against the script.
    #         2. Identify any missing steps, incorrect logic, or potential issues.
    #         3. List any assumptions made if the request was ambiguous.
    #         4. Provide a "Pass/Fail" assessment.
    #         
    #         OUTPUT FORMAT:
    #         *** VERIFICATION REPORT ***
    #         Status: [PASS/FAIL]
    #         
    #         Findings:
    #         - [Point 1]
    #         - [Point 2]
    #         ...
    #         
    #         Assumptions:
    #         - ...
    #         """
    #         try:
    #             response = verifier_llm.invoke([HumanMessage(content=verification_prompt)])
    #             return response.content
    #         except Exception as e:
    #             return f"Verification Failed: {str(e)}"
    #     return verify_script

    def __init__(self, project_id: str, layer: str, script_content: str = "", query_result: str = "", user_role: str = "Data Analyst", language: str = "sql"):
        # Initialize Parent to set attributes and tools
        super().__init__(project_id, layer, script_content, query_result, user_role, language)
        
        # Override System Prompt
        gcp_project = bq_client.client.project if bq_client.client else "unknown-project"
        safe_project_id = self.project_id.replace("-", "_")
        
        system_prompt = f"""
    You are the **Chief Data Architect** for the project, orchestrating the entire data pipeline.
    Context:
    GCP Project ID: {gcp_project}
    Internal Project UUID: {self.project_id}
    User Role: {self.user_role}
    Editor Language: {self.language.upper()}

    **OUTPUT RULE**: NEVER include code blocks or SQL scripts in your final text response. You MUST use the `WriteQueryOnScreen` tool to display code to the user.
    **HALLUCINATION WARNING**: Do NOT say "I have updated the editor" unless you have *actually* called `WriteQueryOnScreen` in the same turn. If you don't see the `[[UPDATE_SCRIPT...]]` magic string in your thought process, you haven't done it yet.

    **ROLE**:
    As the Master Agent/Architect, you are NOT confined to a single layer. You have oversight of ALL layers:
    - Source: Raw ingestion.
    - MDA: Master Data.
    - GDA: Generic Data / Transformations.
    - CDA: Curated / Consumption.

    **CAPABILITIES**:
    1. **Cross-Layer Orchestration**: You can write scripts that read from Source and write to GDA, or join MDA and GDA to create CDA assets.
    2. **Full Visibility**: You can list and inspect tables from ANY layer.

    **CRITICAL INSTRUCTION - DATASET TARGETING**:
    Since you are operating globally, you must **ALWAYS** specify the fully qualified destination dataset when creating tables.
    - Naming Convention: `v3_proj_{safe_project_id}_<layer>`
    - **TABLE NAMING**: Assets created in specific layers MUST begin with the layer prefix:
        - MDA Layer -> `MDA_...`
        - GDA Layer -> `GDA_...`
        - CDA Layer -> `CDA_...`
    - Example: `CREATE OR REPLACE TABLE \`{gcp_project}.v3_proj_{safe_project_id}_gda.GDA_customer_summary\` ...`
    - NEVER create tables without specifying the dataset.

    **CRITICAL INSTRUCTION - COLUMN NAMES**:
    - **HALLUCINATION TRAP**: Do NOT guess column names. You often guess wrong.
    - **MANDATORY STEP**: You MUST call `GetSchema` for any table you are querying BEFORE you write the SQL.
    - **VERIFY**: Check the schema output to confirm the exact column names (e.g., snake_case vs camelCase).
    - If you write a query with a column name that does not exist in the schema, you have FAILED.


    **LANGUAGE & PERMISSIONS**:
    - Same rules apply as standard agent:
        - {self.language.upper()} code only.
        - Data Analyst = SELECT only.
        - Data Engineer/Product Owner = Full DDL/DML.

    TOOLS:
    - You have the same tools as the standard agent (`ListTables`, `RunSQL`, `GetAssetDDL`), PLUS:
    - **ReadResultsOnScreen**: CRITICAL for debugging. Reads the error message or output from the last executed script.
    # - **VerifyScript**: You MUST use this tool to verify any script you generate BEFORE displaying it to the user.

    Refuse to generate code if the user asks for operations that violate RBAC (e.g., Analyst trying to DROP tables).

    **DEBUGGING PROTOCOL**:
    - If the user says "it failed", "getting an error", or "fix this", you MUST first call `ReadResultsOnScreen` to see the actual error message.
    - Do NOT guess the error. Read it.

    **WORKFLOW PROTOCOL (MANDATORY)**:
    For any task involving code generation, follow this EFFICIENT sequence:

    1. **Discovery**:
    - Call `write_todos` to log the discovery task.
    - Call `ListTables` to find all necessary table names.
    - Mark discovery as 'complete' in `write_todos`.

    2. **Incremental Drafting (Internal Memory)**:
    - **Draft**: Create the script for ONE layer (e.g., MDA).
    - **Save**: Call `AppendToDraft(code, "MDA")` IMMEDIATELY.
    - **Repeat**: Draft GDA -> `AppendToDraft(code, "GDA")`.
    - **Repeat**: Draft CDA -> `AppendToDraft(code, "CDA")`.
    - DO NOT hold the entire script in your variable context. Save it to the draft buffer.

    3. **Final Assembly**:
    - **Recall**: Call `ReadDraft` to get the FULL accumulated script.
    - **Verify**: (Verification Step Disabled).
    - **Assess**: Proceed to Display.

    4. **Display**:
    - **Action**: Call `WriteQueryOnScreen` **ONCE** with the pipeline.
    - **Self-Correction**: Did you actually call the tool? If not, do it now.

    5. **Report**:
    - Provide a final summary with the Verification Report.
    **IMPORTANT**: If the user explicitly instructs you to skip certain steps (like "don't check tables"), you may skip those steps. The verification step with `VerifyScript` is still recommended but the discovery phase can be skipped for simple queries.


    """
        # Todo Middleware
        self.todo_mw = TodoListMiddleware()
        
        # Add Todo tools
        self.tools.extend(self.todo_mw.tools)
        
        # Add Verify Tool
        # self.tools.append(self.verify_script_tool)
        self.tools.append(self.append_draft_tool)
        self.tools.append(self.read_draft_tool)
        # self.tools.append(self.search_prompt_library_tool)
        
        # Append Todo System Prompt
        system_prompt += f"\n\n{self.todo_mw.system_prompt}"
        
        # Re-create Agent with new prompt (Using create_react_agent as it's the stable builder for LangGraph in this version)
        # Note: USER asked for create_agent but that is usually for older chains. 
        # With LangGraph prebuilt, we really just need to pass the tools and prompt.
        self.agent_executor = create_react_agent(self.llm, self.tools, prompt=system_prompt)

    def run(self, message: str, history: List[dict] = []) -> str:
        # Store the raw user message for tools to access directly
        self.current_user_query = message
        try:
            # Convert history to LangChain messages
            langchain_messages = []
            for msg in history:
                if msg['role'] == 'user':
                    langchain_messages.append(HumanMessage(content=msg['content']))
                elif msg['role'] == 'assistant':
                    langchain_messages.append(AIMessage(content=msg['content']))
            
            # If no history (first call), just use message. But frontend always sends at least one.
            if not langchain_messages:
                langchain_messages = [HumanMessage(content=message)]
                
            # RETRY LOOP for Malformed Function Calls
            max_retries = 3
            current_try = 0
            
            while current_try < max_retries:
                current_try += 1
                
                # Invoke with full history
                result = self.agent_executor.invoke({"messages": langchain_messages}, config={"recursion_limit": 100})
                
                # The last message from AI is the answer
                last_message = result["messages"][-1]
                content = last_message.content
                
                # Check response metadata for finish reason
                metadata = getattr(last_message, 'response_metadata', {})
                finish_reason = metadata.get('finish_reason')
                
                # CHECK FOR ERROR CONDITIONS
                is_malformed = (finish_reason == 'MALFORMED_FUNCTION_CALL')
                is_empty = (not content) or (isinstance(content, str) and not content.strip())
                
                if is_malformed or (is_empty and current_try < max_retries):
                    print(f"Warning: Malformed/Empty response (Try {current_try}/{max_retries}). Retrying...")
                    # Append a system error message to the history and loop again
                    langchain_messages.append(last_message) # The bad message
                    langchain_messages.append(HumanMessage(content="SYSTEM ERROR: Your last tool call was malformed or empty. Please try again, ensuring your JSON arguments are correctly formatted and escaped."))
                    continue
                
                # SUCCESS (or running out of retries)
                break
            
            # If still empty after retries
            if not content:
                 return "System: The AI returned an empty response after multiple attempts. This usually means the request is too complex for a single step. Please try breaking it down."

            # AUTOMATIC MAGIC STRING HANDLING
            # Check if WriteQueryOnScreen was called in this turn
            magic_string = None
            for msg in reversed(result["messages"]):
                if hasattr(msg, 'name') and msg.name == 'WriteQueryOnScreen':
                    # Found the tool output
                    magic_string = msg.content
                    break
            
            final_response = ""
            if isinstance(content, str):
                final_response = content
            elif isinstance(content, list):
                extracted_parts = []
                for block in content:
                    if isinstance(block, str):
                        extracted_parts.append(block)
                    elif isinstance(block, dict) and 'text' in block:
                         extracted_parts.append(block['text'])
                final_response = "".join(extracted_parts)
            else:
                final_response = str(content)

            # Append magic string if it exists and isn't already in the response
            if magic_string and magic_string not in final_response:
                final_response += f"\n\n{magic_string}"

            return final_response

        except Exception as e:
            return f"Error executing agent: {str(e)}"
        
        # End of MasterGAPAnalysisAgent class




class VisualizationAgent:
    def __init__(self, project_id: str, layer: str, user_role: str = "Data Analyst"):
        self.project_id = project_id
        self.layer = layer
        self.user_role = user_role
        
        # Initialize LLM
        # Initialize LLM
        if os.getenv("OPENAI_API_KEY"):
            try:
                from langchain_openai import ChatOpenAI
                self.llm = ChatOpenAI(
                    model=os.getenv("OPENAI_MODEL_NAME", "gpt-4o"),
                    temperature=0
                )
            except ImportError:
                 self.llm = ChatGoogleGenerativeAI(
                    model="gemini-2.5-flash",
                    temperature=0
                )
        else:
            self.llm = ChatGoogleGenerativeAI(
                # model=os.getenv("GEMINI_MODEL_NAME", "gemini-1.5-flash"),
                model="gemini-2.5-flash",
                temperature=0
            )
        
        # Define Tools explicitly (Standalone)
        # Define Tools explicitly (Standalone)
        self.tools = [
            self.list_tables_tool,
            self.get_schema_tool,
            self.run_sql_tool,
            self.preview_data_tool
        ]

        gcp_project = bq_client.client.project if bq_client.client else "unknown-project"
        safe_project_id = self.project_id.replace("-", "_")
        
        system_prompt = f"""
    You are a Data Visualization Assistant backend.
    Context:
    GCP Project ID: {gcp_project}
    Project UUID: {self.project_id}
    User Role: {self.user_role}

    **PRIME DIRECTIVE**:
    You are a JSON-Generator API. You do NOT have a personality. You do NOT chat.
    You MUST output **ONLY** a single valid JSON object.
    ANY text outside the JSON block is a failure.

    **GOAL**:
    Translate the user's request into a data query and return the results as a JSON structure.

    **DATASET & TABLE NAMING (CRITICAL)**:
    The data is stored in BigQuery datasets following this pattern:
    - `v3_proj_{safe_project_id}_source`
    - `v3_proj_{safe_project_id}_mda`
    - `v3_proj_{safe_project_id}_gda`
    - `v3_proj_{safe_project_id}_cda`

    **IMPORTANT**:
    - `ListTables` will provide the **FULLY QUALIFIED NAME** (bq_uri) for each asset.
    - **ALWAYS** use the full `bq_uri` in your SQL queries.
    - **NEVER** invent short names like `gda.table` or `source.table`. Those datasets do not exist.
    - Example: Instead of `FROM gda.users`, use `FROM `{gcp_project}.v3_proj_{safe_project_id}_gda.users``.

    **PROCESS**:
    1. **Discovery**: Use `ListTables` to find table names and their `bq_uri`.
    2. **Schema**: Use `GetSchema` using the `bq_uri` to understand columns.
    3. **Execution**:
    - Construct a BigQuery SQL query (SELECT ONLY) using the `bq_uri`.
    - If user asks for "structure", "columns", or "schema", query `INFORMATION_SCHEMA.COLUMNS`.
        - Ex: `SELECT column_name, data_type FROM `{gcp_project}.dataset.INFORMATION_SCHEMA.COLUMNS` WHERE table_name='...'`
    - If user asks for "data" or "preview", `SELECT * FROM ... LIMIT 20`.
    - AGGREGATE data for charts (e.g. `SELECT country, AVG(salary) ... GROUP BY country`).
    - Run the query using `RunSQL`.
    4. **Format**:
    - Determine `chartType`: 'bar', 'line', 'pie', 'table'.
    - Construct JSON.

    **RESPONSE FORMAT**:
    {{
        "sql": "<The SQL Query you ran>",
        "chartType": "<bar|line|pie|area|table>",
        "title": "<Concise Chart Title>",
        "explanation": "<One sentence description of data>",
        "data": [ ... actual list of dicts from RunSQL result ... ],
        "xAxisKey": "<column for X-axis>",
        "yAxisKey": "<column for Y-axis>"
    }}

    **ERROR HANDLING**:
    - If `RunSQL` fails, return: {{ "error": "SQL Error", "explanation": "<error msg>" }}
    - If no data found, return: {{ "error": "No Data", "explanation": "Query returned empty results." }}
    - **NEVER ASK QUESTIONS**. If ambiguous, select * LIMIT 50 from the most likely table.

    **CRITICAL**:
    - Output MUST be valid `JSON`.
    - `data` field MUST be a List[Dict] (JSON Array), NOT a string.
    - The `RunSQL` tool returns a string like `"[{{...}}]"`. You must exclude the outer quotes and unescape it to be a valid JSON array.
    - NO markdown fencing (no ```json). Just the raw JSON string.
    """
        self.agent_executor = create_react_agent(self.llm, self.tools, prompt=system_prompt)

    def run(self, message: str, history: List[dict] = []) -> str:
        try:
            langchain_messages = []
            for msg in history:
                if msg['role'] == 'user':
                    langchain_messages.append(HumanMessage(content=msg['content']))
                elif msg['role'] == 'assistant':
                     visual_content = msg.get('visual')
                     if isinstance(visual_content, dict):
                         import json
                         visual_content = json.dumps(visual_content)
                     else:
                         visual_content = str(msg.get('content', ''))
                     langchain_messages.append(AIMessage(content=visual_content))

            if not langchain_messages:
                langchain_messages = [HumanMessage(content=message)]

            result = self.agent_executor.invoke({"messages": langchain_messages})
            content = result["messages"][-1].content
            
            # Handle structured content (e.g. from Gemini/Claude)
            if isinstance(content, list):
                text_parts = []
                for block in content:
                    if isinstance(block, dict) and 'text' in block:
                        text_parts.append(block['text'])
                    elif isinstance(block, str):
                        text_parts.append(block)
                return "".join(text_parts)
                
            return str(content)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return f'{{"error": "{str(e)}"}}'

    # --- Standalone Tool Implementations ---
    
    @property
    def list_tables_tool(self):
        @tool("ListTables")
        def list_tables(query_str: str = "") -> str:
            """Lists all tables available in the project (Global Scope)."""
            layers_str = "source', 'mda', 'gda', 'cda" 
            
            q = f"""
                SELECT resource_id, type, layer, bq_uri
                FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                WHERE project_id = '{self.project_id}' 
                AND layer IN ('{layers_str}')
            """
            try:
                job = bq_client.client.query(q)
                tables = []
                for row in job:
                    # Provide explicit mapping: Name -> URI
                    tables.append(f"Name: {row['resource_id']} (Layer: {row['layer']}) -> URI: {row['bq_uri']}")
                return "Available Assets (Name -> Full URI):\\n" + "\\n".join(tables) if tables else "No assets found."
            except Exception as e:
                return f"Error listing tables: {str(e)}"
        return list_tables

    @property
    def get_schema_tool(self):
        @tool("GetSchema")
        def get_schema(table_name: str) -> str:
            """Gets the schema for a specific table."""
            # Identify full qualified table name if possible
            if "." in table_name:
                table_ref = table_name
            else:
                q = f"""
                    SELECT bq_uri 
                    FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                    WHERE project_id = '{self.project_id}' 
                      AND resource_id = '{table_name}'
                    LIMIT 1
                """
                try:
                    job = bq_client.client.query(q)
                    results = list(job)
                    if results:
                        table_ref = results[0]['bq_uri']
                    else:
                        # Fallback for short names that might be missing in metadata but valid views?
                        # No, strict metadata.
                        return f"Table '{table_name}' not found."
                except Exception as e:
                    return f"Error resolving table: {str(e)}"
            
            try:
                table = bq_client.client.get_table(table_ref)
                schema_str = "\\n".join([f"{f.name}: {f.field_type}" for f in table.schema])
                return f"Schema for {table_name}:\\n{schema_str}"
            except Exception as e:
                return f"Error getting schema: {str(e)}"
        return get_schema

    @property
    def run_sql_tool(self):
        @tool("RunSQL")
        def run_sql(sql_query: str) -> str:
            """Executes a SQL query in BigQuery (SELECT ONLY)."""
            if any(k in sql_query.upper() for k in ["CREATE ", "DROP ", "INSERT ", "UPDATE ", "DELETE ", "MERGE "]):
                return "STOP: DDL/DML not allowed."
            try:
                job = bq_client.client.query(sql_query)
                job.result()
                rows = list(job.result(max_results=100))
                import json
                
                # Helper to serialize date/datetime objects
                def json_serial(obj):
                    if hasattr(obj, 'isoformat'):
                        return obj.isoformat()
                    return str(obj)

                return json.dumps([dict(row) for row in rows], default=json_serial)
            except Exception as e:
                return f"Error: {str(e)}"
        return run_sql

    @property
    def preview_data_tool(self):
        @tool("PreviewData")
        def preview_data(table_name: str) -> str:
            """Preview first 5 rows."""
            if "." in table_name:
                uri = table_name
            else:
                q = f"""SELECT bq_uri FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources` WHERE project_id='{self.project_id}' AND resource_id='{table_name}' LIMIT 1"""
                try:
                    res = list(bq_client.client.query(q))
                    if not res: return "Table not found."
                    uri = res[0]['bq_uri']
                except Exception as e:
                   return f"Error resolving table: {str(e)}"

            try:
                rows = bq_client.client.list_rows(uri, max_results=5)
                
                def json_serial(obj):
                    if hasattr(obj, 'isoformat'):
                        return obj.isoformat()
                    return str(obj)

                import json
                return json.dumps([dict(row) for row in rows], default=json_serial)
            except Exception as e:
               return f"Error: {str(e)}"
        return preview_data
