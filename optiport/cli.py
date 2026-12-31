"""optiport CLI: compare, ask, serve, providers."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from optiport.models import CompareResult, Optimize, TripRequest, VehicleClass

app = typer.Typer(help="OptiPort — find the cheapest/fastest ride across Uber, Ola, Namma Yatri, Rapido, Quick Ride.")
console = Console()


def print_result(res: CompareResult, limit: int = 12) -> None:
    b = res.badges
    console.print(
        f"[bold]{res.pickup.label}[/] → [bold]{res.drop.label}[/]  "
        f"{res.route.distance_km} km · ~{res.route.duration_min:.0f} min road ({res.route.source}) · "
        f"{res.depart_at:%a %H:%M} · {res.city} · optimise: {res.optimize.value}"
    )
    t = Table(show_lines=False)
    for col in ("#", "Option", "Class", "Fare ₹", "Pickup", "Total", "Src", "Tags"):
        t.add_column(col, justify="right" if col in ("#", "Fare ₹", "Pickup", "Total") else "left", no_wrap=col != "Tags")
    for i, o in enumerate(res.options[:limit], 1):
        tags = [n for n, oid in (("cheap", b.cheapest), ("fast", b.fastest), ("value", b.best_value)) if oid == o.id]
        fare = f"{o.fare_low}" if o.fare_low == o.fare_high else f"{o.fare_low}–{o.fare_high}"
        t.add_row(str(i), o.product, o.vehicle_class.value, fare, f"{o.pickup_eta_min:.0f}m", f"{o.total_time_min:.0f}m",
                  o.source.value, ", ".join(tags))
    console.print(t)
    for w in res.warnings:
        console.print(f"[yellow]⚠ {w}[/]")
    if res.recommended:
        r = res.recommended
        console.print(f"[green]Recommended:[/] {r.product} (₹{r.fare_low}–{r.fare_high}, ~{r.total_time_min:.0f} min)")
        if r.deeplink:
            console.print(f"  Book: {r.deeplink}")


@app.command()
def compare(
    pickup: str = typer.Argument(..., help='Pickup place or "lat,lng"'),
    drop: str = typer.Argument(..., help='Drop place or "lat,lng"'),
    optimize: Optimize = typer.Option(Optimize.balanced, "--optimize", "-o"),
    at: Optional[str] = typer.Option(None, "--at", help="Departure time, ISO 8601 (default now)"),
    passengers: int = typer.Option(1, "--passengers", "-p", min=1, max=6),
    luggage: bool = typer.Option(False, "--luggage"),
    vehicle: Optional[list[VehicleClass]] = typer.Option(None, "--vehicle", "-v"),
    provider: Optional[list[str]] = typer.Option(None, "--provider"),
    offline: bool = typer.Option(False, "--offline", help="No network: built-in places + offline routing"),
    json_out: bool = typer.Option(False, "--json"),
):
    """Compare ride options between two places."""
    from optiport.config import get_settings
    from optiport.orchestrator import Orchestrator

    s = get_settings()
    if offline:
        s = s.model_copy(update={"geocoder": "offline", "router": "offline"})
    trip = TripRequest(pickup=pickup, drop=drop, optimize=optimize, depart_at=datetime.fromisoformat(at) if at else None,
                       passengers=passengers, luggage=luggage, vehicle_classes=vehicle or None, providers=provider or None)
    try:
        res = asyncio.run(Orchestrator(s).compare(trip))
    except ValueError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    if json_out:
        console.print_json(res.model_dump_json())
    else:
        print_result(res)


@app.command()
def ask(
    message: str = typer.Argument(..., help="Plain-language request"),
    llm: str | None = typer.Option(None, "--llm", help="anthropic, openai, gemini, groq, openrouter, ollama or openai_compatible"),
    model: str | None = typer.Option(None, "--model", help="model id for the chosen LLM provider"),
):
    """Ask the AI agent, e.g. 'cheapest way from Indiranagar to the airport at 5am'."""
    from optiport.agent import AgentUnavailable, run_agent
    from optiport.config import get_settings
    from optiport.orchestrator import Orchestrator

    s = get_settings()
    overrides = {k: v for k, v in {"agent_provider": llm, "agent_model": model}.items() if v}
    if overrides:
        s = s.model_copy(update=overrides)
    try:
        out = asyncio.run(run_agent(message, Orchestrator(s), settings=s))
    except AgentUnavailable as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    console.print(out["reply"])
    if out["result"]:
        console.print()
        print_result(CompareResult.model_validate(out["result"]), limit=6)


@app.command()
def providers(city: str = "bengaluru"):
    """List providers and products for a city."""
    from optiport.pricing import load_city

    card = load_city(city)
    t = Table("Provider", "Product", "Class")
    for p in card.products:
        if p.enabled:
            t.add_row(p.provider, p.product, p.vehicle_class.value)
    console.print(t)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False):
    """Run the REST API and web UI."""
    import uvicorn

    uvicorn.run("optiport.api.app:create_app", factory=True, host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
