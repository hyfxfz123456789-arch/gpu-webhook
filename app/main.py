import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request

from .admission import AdmissionReview, response
from .config import load_settings
from .mutating import build_patch
from .validating import validate_pod

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "profiles.yaml"


@asynccontextmanager
async def lifespan(app: FastAPI):
    path = Path(os.environ.get("ADMISSION_CONFIG", DEFAULT_CONFIG))
    app.state.settings = load_settings(path)
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.get("/readyz")
async def ready():
    return {"status": "ready"}


def handle(review: AdmissionReview, request: Request, *, mutating: bool = False):
    admission = review.request
    if not admission.applies_to(request.app.state.settings.namespace):
        return response(admission.uid)
    if admission.object is None or admission.object.get("kind") != "Pod":
        return response(admission.uid, allowed=False, code=400, message="expected a Pod object")
    try:
        settings = request.app.state.settings
        if mutating:
            return response(admission.uid, patch=build_patch(admission.object, settings))
        validate_pod(admission.object, settings)
    except ValueError as error:
        return response(admission.uid, allowed=False, message=str(error))
    return response(admission.uid)


@app.post("/mutate")
async def mutate(review: AdmissionReview, request: Request):
    return handle(review, request, mutating=True)


@app.post("/validate")
async def validate(review: AdmissionReview, request: Request):
    return handle(review, request)
