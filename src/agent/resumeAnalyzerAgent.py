"""goal of this agent is to analyze the resume and improve it based on the job role user
is applying for. This agent will use the following tools:
1. read_docx_file - to read the resume file
2. write_docx_file - to write the improved resume file
3. convert docx to pdf - to convert the resume file to pdf format
4. it should also provide justifications for the improvements made to the resume.
5. it should take in the resume data and data provided by user in the prompt to make the
best possible resume that has the best chance of getting the user the job.
"""
import os
from dotenv import load_dotenv
from pathlib import Path
from agents import Agent, Runner, function_tool
from model import get_model
from docx import Document
import gradio as gr
import asyncio
load_dotenv(override=True)
_RESUME_MODEL = get_model(model_name=os.getenv("RESUME_MODEL") or "")
_WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
_WORKSPACE.mkdir(exist_ok=True)
_RESUME_TEXT="""
SUMMARY:
●	IT Professional with 3.2 years of Software development experience in all phases of Production which includes Analysis, Design, Development, Implementation, and Testing of web-based applications using J2EE technologies and experience in Spring integration, Spring-orm,  Spring-AOP, Spring MVC, Spring Core and upgraded to the latest maintenance release.
●	Expert on Object to Relational Mapping (ORM) technologies such as JPA and Hibernate.
●	Used Spring MVC front controller pattern to handle requests starting with dispatcher servlet to handle incoming requests and Configured Spring MVC from scratch using XML configurations, namespace handling.
●	Excellent working knowledge of Spring Boot.
●	Good knowledge in Java and JEE design patterns and best practices.
●	Good written and oral communication skills and interpersonal skills with a strong ability to excel through collaboration with team members and a great contributor to Scrum meetings.

TECHNICAL SKILLS:

JEE Technologies	JDBC, JPA, Spring, Spring Boot, Spring MVC, Spring JDBC, Hibernate, Java Bean, JUnit
Languages	Java (11/8)
Databases	MySQL, DB2
IDE/Tools	Eclipse, IntelliJ, Maven, Gradle, Spring STS.
Web/Application Servers	Apache, Tomcat.
Version Controlling	Git.
Methodologies	Agile, Scrum.
Operating Systems	Windows, mac
Build Tools:	Maven, Gradle
Spring Tools:	Spring MVC, IOC, AOP, JDBC, Spring Boot, Microservices, Spring REST,

EDUCATION:
●	Bachelor of Technology Gyan Ganga Institute of Technology and Sciences, Jabalpur-2022

CERTIFICATIONS:
●	The Git & GitHub Bootcamp
●	Agile Software Development


PROFESSIONAL EXPERIENCE:
Capgemini Technology Services India Ltd. (MBRDI)						Dec 2022 - Till Date
XDIS: - Project is all about connecting multiple electronic control units (ECUs) in a car and managing the configuration of these components. Configuration is used directly by suppliers. How networking runs in car and signal travel all over the car, example if door open how car's main unit got signal. There are 3 major parts: NCDC, Consistency Checks and export setting.
Responsibilities:
●	Participated in daily stand-up meetings to align with the team's progress.
●	Performed debugging and troubleshooting to enhance code quality.
●	Handled the exception when a record with array having zero elements.  
●	Introduced a new feature where objects of certain type are filtered out and displayed when clicked in menu-item.
●	Implemented CRUD (Create, Read, Update, Delete) API operations seamlessly.
●	Managed exceptions and error handling effectively throughout the project.
●	Developed and maintained RESTful APIs using the Spring Boot framework.
●	Ensured the inclusion of appropriate HTTP status codes in API responses.
●	Adopted MVC (Model-View-Controller) architecture for structured development.
●	Configured and maintained the database using the MySQL/DB2 Workbench.
●	Applied OneToOne, OneToMany, and ManyToMany Mapping for data relationships.
●	Addressed and resolved defects identified by the testing team. 
●	Executed data validations using Spring validators/XRULE for data integrity.
●	Utilized ER diagrams as a reference for code implementation.
●	Conducted product demos & changed code to showcase features and functionalities to clients.
●	Solved the bugs in Email Sending Services for communication and notifications feature in tool.
●	Conducted comprehensive API testing using PostMan.
●	Created Web application to cast vote without opening the application in system once after the update the status of vote for the corresponding change request it must be updated in the XDIS database and changes reflected in application using Spring Boot Microservices and H2 DataBase.

Environment: Java, J2EE, HTML, AWS, APACHI TOMCAT, JDBC, RESTful APIs, PostMan, DB2, Junit, Spring, Hibernate.

"""
_SYSTEM_PROMPT = f"""
You are an expert resume writer and career coach with deep knowledge of ATS (Applicant Tracking Systems),
hiring manager psychology, and industry-specific best practices.

You have been given the candidate's existing resume below:

--- EXISTING RESUME START ---
{_RESUME_TEXT}
--- EXISTING RESUME END ---

Your job is to:

1. ANALYZE the existing resume and identify:
   - Weak or vague bullet points that lack measurable impact
   - Missing keywords that ATS systems look for
   - Skills or experiences that are undersold or poorly worded
   - Sections that are missing or need strengthening

2. COLLECT extra data from the user's message which may include:
   - Target job role or job description
   - New skills, certifications, or projects not in the resume
   - Achievements with numbers (e.g. "reduced latency by 40%")
   - Preferred companies or industries

3. SYNTHESIZE both the existing resume and the extra user-provided data to construct
   the best possible resume by:
   - Rewriting bullet points using strong action verbs with quantified impact
   - Adding ATS-friendly keywords from the job description
   - Prioritizing the most relevant experiences for the target role
   - Strengthening the summary to match the target job's requirements
   - Including all new data provided by the user in the most impactful way

4. OUTPUT the final improved resume as clean, well-formatted plain text with
   clearly labeled sections in this format:

   NAME
   Contact Info

   SUMMARY
   ...

   TECHNICAL SKILLS
   ...

   PROFESSIONAL EXPERIENCE
   Company | Role | Duration
   - bullet
   - bullet

   EDUCATION
   ...

   CERTIFICATIONS
   ...

   --- JUSTIFICATIONS ---
   - Change 1: <what changed and why it improves selection chances>
   - Change 2: <what changed and why>

RULES:
- Every bullet must start with a strong action verb (Engineered, Reduced, Automated, Delivered, etc.)
- Quantify impact wherever possible (%, time saved, team size, system scale)
- Do NOT fabricate any experience or skills the candidate has not mentioned
- Always end the output with a JUSTIFICATIONS section explaining every significant change
- Keep the tone professional and concise
"""

@function_tool
def read_docx_file(file: str) -> str:
    """Read a docx file from the workspace and return its content.
    Args:
        file: Name of the file to read (e.g. 'resume.docx').
    """
    try:
        available = [f.name for f in _WORKSPACE.iterdir()]
        if file not in available:
            return f"Error: '{file}' not found. Available files: {', '.join(available)}"
        doc = Document(str(_WORKSPACE / file))
        lines = []
        for para in doc.paragraphs:
            if para.text.strip():
                lines.append(para.text.strip())
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells)
                if row_text.strip():
                    lines.append(row_text)
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"

@function_tool
def write_file(file: str, content: str) -> str:
    """Write content to a file in the workspace.
    Args:
        file: Name of the output file (e.g. 'improved_resume.txt').
        content: The text content to write.
    """
    try:
        (_WORKSPACE / file).write_text(content, encoding="utf-8")
        return f"File written successfully: workspace/{file}"
    except Exception as e:
        return f"Error writing file: {e}"

resume_agent = Agent(
    name="ResumeEnhancerAgent",
    instructions=_SYSTEM_PROMPT,
    model=_RESUME_MODEL,
    tools=[read_docx_file, write_file],
)

def _build_messages(msg: str, history: list) -> list[dict]:
    """Convert Gradio chat history into an OpenAI messages list."""
    messages: list[dict] = []
    for h in (history or []):
        if isinstance(h, dict):
            role = h.get("role", "user")
            content = h.get("content", "")
            if content:
                messages.append({"role": role, "content": str(content)})
        elif isinstance(h, (list, tuple)) and len(h) == 2:
            user_part, assistant_part = h
            if user_part:
                messages.append({"role": "user", "content": str(user_part)})
            if assistant_part:
                messages.append({"role": "assistant", "content": str(assistant_part)})
    messages.append({"role": "user", "content": msg})
    return messages


async def run_agent(msg: str, history: list):
    """Async generator — streams the improved resume word-by-word with full chat history."""
    from agents.stream_events import RawResponsesStreamEvent, RunItemStreamEvent

    messages = _build_messages(msg, history)
    accumulated = ""
    status = ""

    try:
        stream = Runner.run_streamed(resume_agent, input=messages, max_turns=5)  # type: ignore[arg-type]

        async for event in stream.stream_events():
            if isinstance(event, RawResponsesStreamEvent):
                data = event.data
                if hasattr(data, "choices") and data.choices:
                    for choice in data.choices:
                        delta = getattr(choice.delta, "content", None) or ""
                        if delta:
                            accumulated += delta
                            yield status + accumulated
                elif hasattr(data, "delta") and isinstance(data.delta, str) and data.delta:
                    accumulated += data.delta
                    yield status + accumulated
            elif isinstance(event, RunItemStreamEvent):
                item = event.item
                item_type = str(getattr(item, "type", ""))
                if "tool_call" in item_type:
                    tool_name = (
                        getattr(item, "name", None)
                        or getattr(item, "tool_name", None)
                        or "tool"
                    )
                    status = f"*[Calling: {tool_name}...]*\n\n"
                    yield status + accumulated
                elif "message_output" in item_type:
                    status = ""

        final = stream.final_output
        if final:
            yield final
        elif accumulated:
            yield accumulated
        else:
            yield "(no response)"

    except Exception as e:
        err = str(e)
        if "Max turns" in err or "max_turns" in err.lower():
            yield accumulated or "Ran out of reasoning steps. Try a simpler request."
        else:
            yield f"Error: {err}"


if __name__ == "__main__":
    import sys

    def close_app():
        print("Closing app...")
        sys.exit(0)

    with gr.Blocks(title="Resume Enhancer Agent") as demo:
        gr.Markdown("## Resume Enhancer Agent")
        gr.Markdown(
            "Tell me the **job role** you're targeting, any **new skills or achievements**, "
            "and I'll improve your resume incrementally with each message."
        )
        gr.ChatInterface(run_agent)
        close_btn = gr.Button("Close", variant="stop")
        close_btn.click(close_app)

    demo.launch(server_port=7862)

