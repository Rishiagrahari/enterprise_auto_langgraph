from fastapi import FastAPI

app = FastAPI()

@app.get("/public")
def hello():
    return {"message":"Hello World from fastapi"}
