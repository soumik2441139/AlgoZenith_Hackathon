from threading import BoundedSemaphore

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

from .engine import Engine, Runner, generate
from .execution import DockerRunner, build_sandbox_runner
from .inputs import SUPPORTED_STRATEGIES, make_case, parse_input
from .models import (
    ErrorEnvelope, GeneratedTests, GenerateRequest, InputRequest, InputResponse, MinimizeRequest, MutationReport,
    MutationRequest, StructuredError, ValidationReport, ValidationRequest,
)
from .product_contract import (
    PRODUCT_STRATEGY_ALIASES, ProductError, ProductMutationReport, ProductMutationRequest,
    ProductValidationReport, ProductValidationRequest, product_error, product_mutation_report,
    product_validation_report, to_mutation_request, to_validation_request,
)

MAX_BODY_BYTES = 2 * 1024 * 1024
POST_ERRORS = {
    413: {"model": ErrorEnvelope, "description": "Request body exceeds limit"},
    415: {"model": ErrorEnvelope, "description": "JSON content type required"},
    422: {"model": ErrorEnvelope, "description": "Invalid request or input"},
}
WORKFLOW_ERRORS = {**POST_ERRORS, 503: {"model": ErrorEnvelope, "description": "Workflow capacity in use"}}


class ProductErrorEnvelope(ErrorEnvelope):
    error: ProductError


PRODUCT_ERRORS = {status: {**details, "model": ProductErrorEnvelope} for status, details in WORKFLOW_ERRORS.items()}


def error_response(status: int, code: str, message: str, *, retryable=False, fields=None, product=False):
    if product:
        error = product_error(code, message, retryable=retryable, details={"fields": fields or []})
        return JSONResponse(status_code=status, content={"error": error.model_dump(mode="json")})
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
        product = scope.get("path", "").startswith("/api/v1/")
        if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            response = error_response(415, "json_required", "Send application/json.", product=product)
            await response(scope, receive, send)
            return
        data = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            if len(data) + len(body) > MAX_BODY_BYTES:
                response = error_response(413, "body_too_large", "Request exceeds 2 MiB.", product=product)
                await response(scope, receive, send)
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
    engine = Engine(build_sandbox_runner() if runner is None else runner)
    worker = BoundedSemaphore(1)
    generators = BoundedSemaphore(2)
    api = FastAPI(title="CodeDNA Validation Engine", version="1.0.0")
    api.add_middleware(BoundedJSON)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        fields = [{"path": list(error["loc"]), "type": error["type"]} for error in exc.errors()]
        return error_response(422, "invalid_request", "Request schema validation failed.", fields=fields,
                              product=request.url.path.startswith("/api/v1/"))

    @api.exception_handler(ValueError)
    async def invalid_input(request: Request, exc: ValueError):
        product = request.url.path.startswith("/api/v1/")
        if product:
            message = "The formal schema, strategy, or submission exceeds the supported contract."
        else:
            message = str(exc)
        return error_response(422, "invalid_input", message, product=product)

    def limited(semaphore, operation, *args, product=False, **kwargs):
        if not semaphore.acquire(blocking=False):
            return error_response(503, "engine_busy", "Workflow capacity is in use.",
                                  retryable=True, product=product)
        try:
            return operation(*args, **kwargs)
        finally:
            semaphore.release()

    @api.get("/health")
    def health():
        provider = getattr(engine.runner, "provider_name", "docker")
        payload = {
            "status": "ok",
            "sandbox_ready": engine.runner.available(),
            "execution_provider": provider,
        }
        cleanup_failures = getattr(engine.runner, "cleanup_failures", 0)
        if cleanup_failures:
            payload["cleanup_failures"] = cleanup_failures
        return payload

    @api.get("/capabilities")
    def capabilities():
        return {"schema_version": "1", "languages": ["cpp17"], "comparator": "tokens",
                "strategies": sorted(SUPPORTED_STRATEGIES), "max_concurrent_workflows": 1,
                "max_concurrent_generators": 2, "product_strategy_aliases": PRODUCT_STRATEGY_ALIASES}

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

    def product_validate_operation(request):
        report = engine.validate(to_validation_request(request))
        return product_validation_report(report, request)

    def product_mutation_operation(request):
        report = engine.mutation(to_mutation_request(request))
        # An executed partial workflow is a report, including its structured error,
        # not a transport outage. Preserve matrix evidence and unattempted mutants.
        return product_mutation_report(report, request)

    @api.post("/api/v1/validate", response_model=ProductValidationReport, responses=PRODUCT_ERRORS)
    def product_validate(request: ProductValidationRequest):
        return limited(worker, product_validate_operation, request, product=True)

    @api.post("/api/v1/evaluate-suite", response_model=ProductMutationReport, responses=PRODUCT_ERRORS)
    def product_evaluate_suite(request: ProductMutationRequest):
        return limited(worker, product_mutation_operation, request, product=True)

    return api


app = create_app()
