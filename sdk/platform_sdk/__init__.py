"""Workflow-side SDK: use an agent from a business process.

The engine-neutral part is `platform_sdk.client`, a small HTTP client for the
agent lifecycle manager. Each workflow engine gets a thin connector on top of it:

    platform_sdk.temporal    for Temporal workflows

Any other engine can use the client directly, or call the manager's HTTP API
without this package at all.
"""
