"""
Entry point for the Enterprise Automation Agent.

Starts the Gradio UI on http://localhost:7860

Usage:
    python main.py
"""
from src.ui.app import build_ui

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(override=True)

    print("=" * 50)
    print("  Enterprise Automation Agent")
    print("=" * 50)
    print("Starting UI at http://localhost:7860")
    print("Press Ctrl+C to stop.")

    app = build_ui()
    app.launch(server_name="0.0.0.0", server_port=7861, share=False)
