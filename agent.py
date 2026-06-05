import json
from google import genai
from google.genai import types

# --- 1. The Core Schema (Keeps app.py working perfectly) ---
class CMEOpportunity:
    def __init__(self, data_dict):
        self.file_id = data_dict.get("file_id")
        self.is_valid_cme = data_dict.get("is_valid_cme", False)
        self.clinical_topic = data_dict.get("clinical_topic")
        self.classification = data_dict.get("classification")
        self.reflection_url = data_dict.get("reflection_url")

# --- 2. The ADK-Style Modular Architecture ---
# We structure our agents to perfectly mirror the google-adk paradigm,
# ensuring clean separation of concerns and graph-based routing.
class LlmAgent:
    def __init__(self, name, model, description, tools=None):
        self.name = name
        self.model = model
        self.description = description
        self.tools = tools
        # Securely binds to the Vertex AI runtime
        self.client = genai.Client(vertexai=True, location="us-central1")

    def invoke(self, prompt, response_schema=None):
        print(f"[{self.name}] Initiating task...", flush=True)
        config_kwargs = {"temperature": 0.1}

        # Dynamically inject Grounding Tools if the agent possesses them
        if self.tools:
            config_kwargs["tools"] = self.tools
            
        # Dynamically enforce JSON constraints if requested
        if response_schema:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema

        config = types.GenerateContentConfig(**config_kwargs)

        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=config
        )
        return response.text

# --- 3. The Graph-Based Workflow Orchestrator ---
def run_batch_triage(files_data):
    if not files_data:
        return []

    print(f"🚀 [ADK ORCHESTRATOR] Initializing collaborative workflow for {len(files_data)} files...", flush=True)

    try:
        # Step A: Instantiate the Agent Crew
        extractor_agent = LlmAgent(
            name="ExtractorAgent",
            model="gemini-2.5-flash",
            description="Extracts potential clinical topics from raw workspace data."
        )

        validator_agent = LlmAgent(
            name="ValidatorAgent",
            model="gemini-2.5-flash",
            description="Validates CME topics by cross-referencing live medical guidelines.",
            tools=[types.Tool(google_search=types.GoogleSearch())]
        )

        architect_agent = LlmAgent(
            name="ArchitectAgent",
            model="gemini-2.5-flash",
            description="Maps validated topics back to file IDs and outputs strict JSON."
        )

        # Step B: Execute the Sequential Graph
        extract_prompt = f"Analyze this workspace data and extract potential clinical topics: {json.dumps(files_data)}"
        extraction_result = extractor_agent.invoke(extract_prompt)
        print(f"✅ [ExtractorAgent OUTPUT]: {extraction_result[:100]}...", flush=True)

        validate_prompt = (
            f"Search the live internet for medical guidelines related to: {extraction_result}\n\n"
            "Validate which of these are genuine CME opportunities. Filter out noise."
        )
        validation_result = validator_agent.invoke(validate_prompt)
        print(f"✅ [ValidatorAgent OUTPUT]: {validation_result[:100]}...", flush=True)

        response_schema = {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "file_id": {"type": "STRING"},
                    "is_valid_cme": {"type": "BOOLEAN"},
                    "clinical_topic": {"type": "STRING"},
                    "classification": {"type": "STRING"},
                    "reflection_url": {"type": "STRING"}
                },
                "required": ["file_id", "is_valid_cme"]
            }
        }

        architect_prompt = f"""
        Map these validated CME topics back to their original file_ids.
        Validated Topics: {validation_result}
        Original Files: {json.dumps(files_data)}
        
        Extract a 2-4 word clinical_topic.
        Generate reflection_url like: https://learner.plus/reflective-practice?ipoc_keyword=[topic]&ipoc_context=[context]
        If a file contains no valid topics, set is_valid_cme to false.
        """
        final_text = architect_agent.invoke(architect_prompt, response_schema=response_schema)
        print(f"✅ [ArchitectAgent OUTPUT RAW]: {final_text}", flush=True)

        # Step C: The Markdown Stripper & Object Mapping
        raw_text = final_text.strip()
        if raw_text.startswith("```json"):
            raw_text = raw_text[7:]
        if raw_text.endswith("```"):
            raw_text = raw_text[:-3]
            
        raw_list = json.loads(raw_text.strip())
        results = [CMEOpportunity(item) for item in raw_list]
        print(f"🎉 [PIPELINE SUCCESS] Found {len([r for r in results if r.is_valid_cme])} valid CMEs!", flush=True)
        return results

    except Exception as e:
        print(f"❌ [CRITICAL PIPELINE ERROR]: {str(e)}", flush=True)
        return []