from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import typer
import yaml
from dotenv import load_dotenv

from app.agent.agent import Agent
from app.agent.llm import build_llm
from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.domain.business import BusinessConfigError, load_business_config
from app.services.backup import BackupError, backup_sqlite_database
from app.services.business_config import BusinessRegistry, import_business_config
from app.services.conversations import touch_inbound
from app.services.google_calendar import build_google_calendar
from app.services.lgpd import export_customer_data, purge_expired_data
from app.services.messages import record_inbound

load_dotenv()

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


@business_app.command("init")
def init_business(
    slug: Annotated[str | None, typer.Option("--slug", help="Slug do negócio.")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Nome exibido.")] = None,
    phone_number_id: Annotated[
        str | None, typer.Option("--phone-number-id", help="Phone Number ID da Meta.")
    ] = None,
    owner_wa_id: Annotated[
        str | None, typer.Option("--owner-wa-id", help="WhatsApp pessoal do dono, só dígitos.")
    ] = None,
    calendar_id: Annotated[
        str | None, typer.Option("--calendar-id", help="ID da agenda Google.")
    ] = None,
    token_env: Annotated[
        str, typer.Option("--token-env", help="Variável de ambiente do token da Meta.")
    ] = "WHATSAPP_ACCESS_TOKEN",
    address: Annotated[str | None, typer.Option("--address", help="Endereço.")] = None,
    timezone: Annotated[str, typer.Option("--timezone")] = "America/Sao_Paulo",
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Arquivo de destino."),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Sobrescreve o arquivo.")] = False,
) -> None:
    """Cria um YAML inicial válido para um novo negócio."""

    slug = slug or typer.prompt("Slug do negócio (ex.: barbearia-do-joao)")
    name = name or typer.prompt("Nome exibido")
    phone_number_id = phone_number_id or typer.prompt("Phone Number ID da Meta")
    owner_wa_id = owner_wa_id or typer.prompt("WhatsApp pessoal do dono, só dígitos")
    address = address or typer.prompt("Endereço")
    if calendar_id is None:
        calendar_id = typer.prompt("Calendar ID (pode deixar vazio)", default="")

    destination = output or Path("secrets") / f"{slug}.yaml"
    if destination.exists() and not force:
        typer.secho(
            f"Arquivo já existe: {destination}. Use --force para sobrescrever.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    data = {
        "schema_version": 1,
        "slug": slug,
        "display_name": name,
        "timezone": timezone,
        "currency": "BRL",
        "address": address,
        "phone_number_id": phone_number_id,
        "whatsapp_token_env": token_env,
        "owner_wa_id": owner_wa_id,
        "google_calendar_id": calendar_id or None,
        "assistant_name": f"Assistente virtual da {name}",
        "welcome_message": (
            f"Olá! Sou a assistente virtual da {name}. Posso informar serviços, "
            "ver horários, agendar, remarcar ou cancelar."
        ),
        "handoff_message": (
            f"Vou chamar uma pessoa da {name} para continuar seu atendimento. "
            "Um momento, por favor."
        ),
        "owner_alert_template": "",
        "reminder_day_before_template": "",
        "reminder_30m_template": "",
        "payment_mode": "none",
        "pay_now_discount_percent": 0,
        "pix_key": "",
        "payment_link": "",
        "business_hours": {
            "monday": [{"open": "09:00", "close": "18:00"}],
            "tuesday": [{"open": "09:00", "close": "18:00"}],
            "wednesday": [{"open": "09:00", "close": "18:00"}],
            "thursday": [{"open": "09:00", "close": "18:00"}],
            "friday": [{"open": "09:00", "close": "18:00"}],
            "saturday": [{"open": "09:00", "close": "13:00"}],
            "sunday": [],
        },
        "slot_interval_minutes": 15,
        "buffer_minutes": 10,
        "min_notice_minutes": 0,
        "max_advance_days": 60,
        "professionals": [{"id": "principal", "name": "Profissional principal"}],
        "services": [
            {
                "id": "servico-exemplo",
                "name": "Serviço exemplo",
                "duration_minutes": 30,
                "price_cents": 0,
                "professional_ids": ["principal"],
            }
        ],
    }

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    try:
        config = load_business_config(destination)
    except BusinessConfigError as exc:
        typer.secho(f"YAML criado, mas inválido: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.secho(f"Negócio criado: {config.display_name} ({config.slug})", fg=typer.colors.GREEN)
    typer.echo(f"Arquivo: {destination}")
    typer.echo("Próximos passos:")
    typer.echo("1. edite serviços, preços, profissionais e horários;")
    typer.echo("2. rode: python -m app.cli business doctor")
    typer.echo(f"3. importe: python -m app.cli business import {destination}")


@business_app.command("doctor")
def doctor(
    business: Annotated[
        str | None,
        typer.Option("--business", help="Verifica apenas este slug."),
    ] = None,
) -> None:
    """Verifica configuração, credenciais e riscos antes do teste real."""

    settings = get_settings()
    try:
        businesses = BusinessRegistry(settings.business_config_dir).load_all()
    except BusinessConfigError as exc:
        typer.secho(f"Erro ao carregar configurações: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if business:
        if business not in businesses:
            typer.secho(f"Negócio não encontrado: {business}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        businesses = {business: businesses[business]}

    failures: list[str] = []
    warnings: list[str] = []

    def check(label: str, ok: bool, *, fatal: bool = True, detail: str = "") -> None:
        icon = "OK " if ok else ("FALHA" if fatal else "AVISO")
        color = typer.colors.GREEN if ok else (typer.colors.RED if fatal else typer.colors.YELLOW)
        typer.secho(f"[{icon}] {label}{': ' + detail if detail else ''}", fg=color)
        if not ok:
            (failures if fatal else warnings).append(label)

    check("App Secret da Meta", settings.whatsapp_app_secret is not None)
    check("Verify Token", settings.whatsapp_verify_token is not None)
    check("Chave do LLM", settings.llm_api_key is not None)
    google_ready = settings.google_service_account_json is not None or (
        settings.google_service_account_file is not None
        and settings.google_service_account_file.is_file()
    )
    check(
        "Credencial Google",
        google_ready,
        fatal=False,
        detail="necessária para agenda",
    )

    for config in businesses.values():
        typer.echo(f"\n--- {config.display_name} ({config.slug}) ---")
        token_ok = bool(os.environ.get(config.whatsapp_token_env))
        if config.whatsapp_token_env == "WHATSAPP_ACCESS_TOKEN":
            token_ok = token_ok or settings.whatsapp_access_token is not None
        check(
            f"Token WhatsApp em {config.whatsapp_token_env}",
            token_ok,
        )
        check(
            "Agenda Google configurada",
            config.google_calendar_id is not None,
            fatal=False,
            detail="sem agenda o bot não agenda",
        )
        check(
            "Credencial Google disponível",
            google_ready,
            fatal=False,
            detail="service account",
        )
        if config.payment_mode != "none":
            check(
                "Pagamento com Pix ou link",
                bool(config.pix_key or config.payment_link),
                fatal=False,
                detail="pagamento agora ficará indisponível",
            )
        if not config.reminder_day_before_template or not config.reminder_30m_template:
            check(
                "Templates de lembrete",
                False,
                fatal=False,
                detail="fora da janela de 24h o texto não envia",
            )

    if warnings:
        typer.echo("\nAvisos:")
        for warning in warnings:
            typer.echo(f"- {warning}")
    if failures:
        typer.secho("\nCorrija as falhas antes do teste real.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    typer.secho("\nConfiguração pronta para o próximo passo.", fg=typer.colors.GREEN)


@business_app.command("simulate")
def simulate(
    business: Annotated[str, typer.Option("--business", help="Slug do negócio.")],
    wa_id: Annotated[str, typer.Option("--wa-id", help="WhatsApp que está falando.")],
    message: Annotated[str, typer.Option("--message", "-m", help="Mensagem de teste.")],
    role: Annotated[
        str,
        typer.Option("--as", help="customer ou owner"),
    ] = "customer",
) -> None:
    """Testa o agente localmente, sem enviar mensagem pela Meta."""

    if role not in {"customer", "owner"}:
        typer.secho("--as deve ser customer ou owner", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    async def _run() -> None:
        settings = get_settings()
        try:
            config = BusinessRegistry(settings.business_config_dir).get(business)
        except BusinessConfigError as exc:
            typer.secho(f"Negócio não encontrado: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        llm = build_llm(settings)
        if llm is None:
            typer.secho("LLM_API_KEY não configurada.", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        calendar = build_google_calendar(settings)
        try:
            async with get_sessionmaker(settings)() as session:
                conversation = await touch_inbound(
                    session,
                    business_slug=config.slug,
                    wa_id=wa_id,
                    occurred_at=datetime.now(UTC),
                    customer_name="Dono" if role == "owner" else None,
                )
                await record_inbound(
                    session,
                    business_slug=config.slug,
                    conversation_id=conversation.id,
                    wa_message_id=f"sim-{uuid4()}",
                    content=message,
                )
                await session.commit()

                agent = Agent(llm=llm, settings=settings)
                result = await agent.run(
                    session=session,
                    calendar=calendar,
                    business=config,
                    conversation=conversation,
                    wa_id=wa_id,
                    user_text=message,
                    role=role,
                )
                await session.commit()
        finally:
            await llm.close()
            if calendar is not None:
                await calendar.close()

        if result.handoff_reason:
            typer.secho(f"[HANDOFF] {result.handoff_reason}", fg=typer.colors.YELLOW)
        elif result.reply:
            typer.secho(f"[BOT] {result.reply}")
        else:
            typer.secho("[BOT] sem resposta", fg=typer.colors.YELLOW)

    asyncio.run(_run())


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


@maintenance_app.command("backup")
def backup(
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Arquivo de destino."),
    ] = None,
) -> None:
    """Gera um backup consistente do banco SQLite."""

    settings = get_settings()
    destination = output or Path("backups") / f"app-{datetime.now():%Y%m%d-%H%M%S}.db"
    try:
        result = backup_sqlite_database(settings.database_url, destination)
    except BackupError as exc:
        typer.secho(f"Backup falhou: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Backup criado: {result}")


@maintenance_app.command("export")
def export(
    business_slug: Annotated[str, typer.Option("--business", help="Slug do negócio.")],
    wa_id: Annotated[str, typer.Option("--wa-id", help="WhatsApp do cliente, só dígitos.")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Arquivo JSON de destino."),
    ] = None,
) -> None:
    """Exporta todos os dados de um cliente para um arquivo JSON."""

    async def _run() -> dict[str, object]:
        settings = get_settings()
        async with get_sessionmaker(settings)() as session:
            return await export_customer_data(
                session,
                business_slug=business_slug,
                wa_id=wa_id,
            )

    data = asyncio.run(_run())
    digest = hashlib.sha256(wa_id.encode()).hexdigest()[:12]
    destination = output or Path("exports") / f"{business_slug}-{digest}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    typer.echo(f"Exportação criada: {destination}")


if __name__ == "__main__":
    app()
