from openai import OpenAI
from dotenv import load_dotenv
import os
 
# Load environment variables
load_dotenv()
 
# Initialize client with API key
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
print("API KEY:", os.getenv("OPENAI_API_KEY"))
 
response = client.chat.completions.create(
    model="gpt-4.1",
    messages=[
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Explain Generative AI simply."}
    ]
)
 
print(response.choices[0].message["content"])