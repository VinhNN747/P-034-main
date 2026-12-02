import logging

import pytest

from src.backend_ai.gateway.pipeline.request_pipeline import RequestPipeline
from src.shared.dtos.gateway import GatewayRequest


@pytest.mark.asyncio
async def test_request_pipeline_logs_processing_time_for_each_request(caplog):
    pipeline = RequestPipeline()
    request = GatewayRequest(
        request_id="processing-time-log",
        application_id="app-1",
        prompt="1 + 1 = ?",
    )

    with caplog.at_level(logging.INFO, logger="src.backend_ai.gateway.pipeline.request_pipeline"):
        result = await pipeline.run(request, understander="rule", decomposer="none")

    processing_time_records = [
        record for record in caplog.records
        if "processing_time" in record.getMessage().lower()
    ]
    assert len(processing_time_records) == 1
    assert processing_time_records[0].levelno >= logging.INFO
    assert processing_time_records[0].getMessage()
    assert result is not None


@pytest.mark.asyncio
async def test_request_pipeline_response_is_unchanged_when_logging_processing_time(caplog):
    pipeline = RequestPipeline()
    request = GatewayRequest(
        request_id="processing-time-log-response",
        application_id="app-1",
        prompt="1 + 1 = ?",
    )

    with caplog.at_level(logging.INFO, logger="src.backend_ai.gateway.pipeline.request_pipeline"):
        result = await pipeline.run(request, understander="rule", decomposer="none")

    assert result.request.request_id == request.request_id
    assert result.validation is not None
    assert result.semantic_analysis is not None
    assert result.decomposition is not None
    assert result.traces
