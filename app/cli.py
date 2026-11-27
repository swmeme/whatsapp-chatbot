from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.domain.business import BusinessConfigError, load_business_config
from app.services.business_config import BusinessRegistry, import_business_config
from app.services.lgpd import purge_expired_data

app = typer.Typer(no_args_is_help=True, help="Administração da recepcionista virtual.")
business_app = typer.Typer(no_args_is_help=True, help="Configurações dos negócios.")
maintenance_app = typer.Typer(no_args_is_help=True, help="Retenção e manutenção.")
app.add_typer(business_app, name="business")
app.add_typer(maintenance_app, name="maintenance")


def _config_dir() -> Path:
    return get_settings().business_config_dir


@business_app.command("validate")
def validate_business(
    path: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True, help="Arquivo YAML."),
    ],
) -> None:
    """Valida um arquivo de configuração sem instalá-lo."""
    try:
        config = load_business_config(path)
    except BusinessConfigError as exc:
        typer.secho(f"Configuração inválida: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.secho(
        f"Configuração válida: {config.display_name} ({config.slug})",
        fg=typer.colors.GREEN,
    )


@business_app.command("import")
def import_business(
    path: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True, help="Arquivo YAML."),
    ],
    replace: Annotated[
        bool,
        typer.Option("--replace", help="Substitui uma configuração já existente."),
    ] = False,
) -> None:
    """Valida e instala um negócio no diretório de configuração."""
    config_dir = _config_dir()
    try:
        config, destination = import_business_config(path, config_dir, replace=replace)
    except BusinessConfigError as exc:
        typer.secho(f"Não foi possível importar: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.secho(
        f"Negócio importado: {config.display_name} ({config.slug})",
        fg=typer.colors.GREEN,
    )
    typer.echo(f"Arquivo: {destination}")


@business_app.command("list")
def list_businesses() -> None:
    """Lista os negócios configurados."""
    try:
        businesses = BusinessRegistry(_config_dir()).load_all()
    except BusinessConfigError as exc:
        typer.secho(f"Erro ao carregar configurações: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if not businesses:
        typer.echo("Nenhum negócio configurado.")
        return

    typer.echo(f"{'SLUG':<24} {'NOME':<30} {'SERVIÇOS':>8} {'PROFISSIONAIS':>13} {'AGENDA':>10}")
    for config in businesses.values():
        calendar = "sim" if config.google_calendar_id else "não"
        typer.echo(
            f"{config.slug:<24} {config.display_name:<30} {len(config.services):>8} "
            f"{len(config.professionals):>13} {calendar:>10}"
        )


@maintenance_app.command("purge")
def purge(
    retention_days: Annotated[
        int | None,
        typer.Option("--days", help="Sobrescreve DATA_RETENTION_DAYS."),
    ] = None,
) -> None:
    """Remove mensagens e eventos mais antigos que a retenção configurada."""

    async def _run() -> dict[str, int]:
        settings = get_settings()
        async with get_sessionmaker(settings)() as session:
            result = await purge_expired_data(
                session,
                settings,
                retention_days=retention_days,
            )
            await session.commit()
            return result

    result = asyncio.run(_run())
    typer.echo(
        "Retenção aplicada: "
        f"{result['messages']} mensagens, {result['events']} eventos, "
        f"{result['conversations']} conversas removidas."
    )


if __name__ == "__main__":
    app()
