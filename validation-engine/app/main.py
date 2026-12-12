from threading import BoundedSemaphore

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

from .engine import Engine, Runner, generate
from .execution import DockerRunner
from .inputs import SUPPORTED_STRATEGIES, make_case, parse_input
from .models import (
    ErrorEnvelope, GeneratedTests, GenerateRequest, InputRequest, InputResponse, MinimizeRequest, MutationReport,
    MutationRequest, StructuredError, ValidationReport, ValidationRequest,
)

MAX_BODY_BYTES = 2 * 1024 * 1024
POST_ERRORS = {
    413: {"model": ErrorEnvelope, "description": "Request body exceeds limit"},
    415: {"model": ErrorEnvelope, "description": "JSON content type required"},
    422: {"model": ErrorEnvelope, "description": "Invalid request or input"},
}
WORKFLOW_ERRORS = {**POST_ERRORS, 503: {"model": ErrorEnvelope, "description": "Workflow capacity in use"}}


def error_response(status: int, code: str, message: str, *, retryable=False, fields=None):
    error = StructuredError(code=code, message=message, retryable=retryable, fields=fields or [])
    return JSONResponse(status_code=status, content={"error": error.model_dump()})


class BoundedJSON:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            await error_response(415, "json_required", "Send application/json.")(scope, receive, send)
            return
        data = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            if len(data) + len(body) > MAX_BODY_BYTES:
                await error_response(413, "body_too_large", "Request exceeds 2 MiB.")(scope, receive, send)
                return
            data.extend(body)
            if not message.get("more_body", False):
                break

        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(data), "more_body": False}

        await self.app(scope, replay, send)


def create_app(runner: Runner | None = None) -> FastAPI:
    engine = Engine(DockerRunner() if runner is None else runner)
    worker = BoundedSemaphore(1)
    generators = BoundedSemaphore(2)
    api = FastAPI(title="CodeDNA Validation Engine", version="1.0.0")
    api.add_middleware(BoundedJSON)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError):
        fields = [{"path": list(error["loc"]), "type": error["type"]} for error in exc.errors()]
        return error_response(422, "invalid_request", "Request schema validation failed.", fields=fields)

    @api.exception_handler(ValueError)
    async def invalid_input(_request: Request, exc: ValueError):
        return error_response(422, "invalid_input", str(exc))

    def limited(semaphore, operation, *args, **kwargs):
        if not semaphore.acquire(blocking=False):
            return error_response(503, "engine_busy", "Workflow capacity is in use.", retryable=True)
        try:
            return operation(*args, **kwargs)
        finally:
            semaphore.release()

    @api.get("/health")
    def health():
        return {"status": "ok", "sandbox_ready": engine.runner.available()}

    @api.get("/capabilities")
    def capabilities():
        return {"schema_version": "1", "languages": ["cpp17"], "comparator": "tokens",
                "strategies": sorted(SUPPORTED_STRATEGIES), "max_concurrent_workflows": 1,
                "max_concurrent_generators": 2}

    @api.post("/v1/validate-input", response_model=InputResponse, responses=POST_ERRORS)
    def validate_input(request: InputRequest):
        case = make_case(request.problem, parse_input(request.problem, request.stdin), "provided")
        return InputResponse(canonical_stdin=case.stdin)

    @api.post("/v1/generate-tests", response_model=GeneratedTests, responses=WORKFLOW_ERRORS)
    def generate_tests(request: GenerateRequest):
        return limited(generators, generate, request)

    @api.post("/v1/validate-solution", response_model=ValidationReport, responses=WORKFLOW_ERRORS)
    def validate_solution(request: ValidationRequest):
        return limited(worker, engine.validate, request)

    @api.post("/v1/minimize-counterexample", response_model=ValidationReport, responses=WORKFLOW_ERRORS)
    def minimize_counterexample(request: MinimizeRequest):
        return limited(worker, engine.validate, request, stdin=request.stdin)

    @api.post("/v1/evaluate-test-suite", response_model=MutationReport, responses=WORKFLOW_ERRORS)
    def evaluate_test_suite(request: MutationRequest):
        return limited(worker, engine.mutation, request)

    return api


app = create_app()
