from datetime import date
import time

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.dependencies.profile import get_authorized_profile
from app.schemas.profile import ProfileResponse
from app.schemas.relatorio import (
    CategoriaResponse,
    RelatorioCancel,
    RelatorioCreate,
    RelatorioListResponse,
    RelatorioResponse,
    RelatorioSummary,
    RelatorioUpdate,
    ReportType,
)
from app.services.profile import get_profile_id
from app.schemas.historico import HistoricoResponse
from app.services.historico import registrar, consultar
from app.services.relatorios import (
    CADASTRO_SECTIONS,
    CATEGORY_COLUMNS,
    REPORT_JOINS,
    SUMMARY_COLUMNS,
    VISIBLE_REPORT,
    get_relatorio_or_404,
    report_parameters,
    require_current_report,
    validate_categories,
)


router = APIRouter(prefix="/v1", tags=["relatorios"])
_CATEGORIES_CACHE_TTL_SECONDS = 300.0
_categories_cache: tuple[list[CategoriaResponse], float] | None = None


async def require_discente(session: AsyncSession, discente_id: int, *, lock: bool = False) -> None:
    """Garante que o discente existe e, se solicitado, bloqueia alterações concorrentes."""
    suffix = "FOR SHARE" if lock else ""
    result = await session.execute(text(f"""
        SELECT id_discente FROM public."Discente"
        WHERE id_discente = :id AND data_exclusao IS NULL {suffix}
    """), {"id": discente_id})
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Discente não encontrado.")


@router.get(
    "/discentes/{discente_id}/relatorios", response_model=RelatorioListResponse,
    summary="Listar relatórios do discente (RF07)",
    responses={404: {"description": "Discente não encontrado"}},
)
async def list_relatorios(
    discente_id: int = Path(ge=1, le=9223372036854775807),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=6, ge=1, le=100),
    q: str | None = Query(default=None, min_length=1, max_length=200),
    report_type: ReportType | None = None,
    report_status: str | None = Query(default=None, alias="status", pattern="^(ABERTO|EM_ATENDIMENTO|ENCAMINHADO|CONCLUIDO|CANCELADO)$"),
    opened_from: date | None = None,
    opened_to: date | None = None,
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> RelatorioListResponse:
    """Lista relatórios visíveis do discente aplicando filtros e paginação."""
    parameters: dict[str, object] = {"discente_id": discente_id}
    where = f"r.id_discente = :discente_id AND {VISIBLE_REPORT}"
    if opened_from and opened_to and opened_from > opened_to:
        raise HTTPException(status_code=422, detail="O início do período deve ser anterior ou igual ao fim.")
    if q is not None:
        where += " AND (strpos(lower(r.resumo_demanda), lower(:q)) > 0 OR strpos(lower(coalesce(r.demanda_apresentada, '')), lower(:q)) > 0)"
        parameters["q"] = q.strip()
    if report_type is not None:
        where += " AND r.tipo_relatorio = :report_type"
        parameters["report_type"] = report_type.value
    if report_status is not None:
        where += " AND r.status::text = :status"
        parameters["status"] = report_status
    if opened_from is not None:
        where += " AND r.data_abertura >= :opened_from"
        parameters["opened_from"] = opened_from
    if opened_to is not None:
        where += " AND r.data_abertura < CAST(:opened_to AS date) + INTERVAL '1 day'"
        parameters["opened_to"] = opened_to

    result = await session.execute(text(f"""
        WITH discente_ok AS (
            SELECT id_discente FROM public."Discente"
            WHERE id_discente = :discente_id AND data_exclusao IS NULL
        ),
        filtered AS (
            SELECT {SUMMARY_COLUMNS}
            {REPORT_JOINS}
            WHERE {where} AND EXISTS (SELECT 1 FROM discente_ok)
        ),
        counted AS (
            SELECT (SELECT count(*) FROM discente_ok) AS discente_exists,
                   (SELECT count(*) FROM filtered) AS total
        )
        SELECT counted.discente_exists, counted.total, f.*
        FROM counted
        LEFT JOIN LATERAL (
            SELECT * FROM filtered
            ORDER BY opened_at DESC, id DESC
            LIMIT :limit OFFSET :offset
        ) f ON TRUE
    """), {**parameters, "limit": page_size, "offset": (page - 1) * page_size})
    rows = result.mappings().all()
    if not rows or rows[0]["discente_exists"] == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Discente não encontrado.")
    total = rows[0]["total"]
    return RelatorioListResponse(
        items=[
            RelatorioSummary(**{k: v for k, v in row.items() if k not in ("discente_exists", "total")})
            for row in rows
            if row["id"] is not None
        ],
        total=total, page=page, page_size=page_size,
    )


@router.get("/relatorios/categorias", response_model=list[CategoriaResponse], summary="Consultar opções do relatório de Cadastro")
async def list_categorias(
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> list[CategoriaResponse]:
    """Retorna o catálogo de categorias de Cadastro, usando cache curto por processo."""
    global _categories_cache
    use_cache = type(session) is AsyncSession
    if use_cache and _categories_cache is not None and time.monotonic() < _categories_cache[1]:
        return _categories_cache[0]
    query = text(f"""
        SELECT {CATEGORY_COLUMNS} FROM public."CategoriaAcessibilidade" c
        WHERE c.ativo = TRUE AND c.subgrupo IN :sections
        ORDER BY c.ordem, c.id_categoria
    """).bindparams(bindparam("sections", expanding=True))
    result = await session.execute(query, {"sections": CADASTRO_SECTIONS})
    categories = [CategoriaResponse(**row) for row in result.mappings().all()]
    if use_cache:
        _categories_cache = (categories, time.monotonic() + _CATEGORIES_CACHE_TTL_SECONDS)
    return categories


@router.get(
    "/relatorios/{relatorio_id}", response_model=RelatorioResponse,
    summary="Consultar relatório (RF07)",
    responses={404: {"description": "Relatório não encontrado"}},
)
async def get_relatorio(
    relatorio_id: int = Path(ge=1, le=9223372036854775807),
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> RelatorioResponse:
    """Retorna o relatório e suas categorias para consulta autenticada."""
    return await get_relatorio_or_404(session, relatorio_id)


@router.post(
    "/discentes/{discente_id}/relatorios", response_model=RelatorioResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cadastrar relatório (RF08)",
    responses={404: {"description": "Discente não encontrado"}},
)
async def create_relatorio(
    data: RelatorioCreate,
    discente_id: int = Path(ge=1, le=9223372036854775807),
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> RelatorioResponse:
    """Cria uma demanda, valida categorias e registra a operação de auditoria."""
    await require_discente(session, discente_id, lock=True)
    author_id = await get_profile_id(session, profile)
    categories = await validate_categories(session, data.categories)
    parameters = {**report_parameters(data, categories), "discente_id": discente_id, "author_id": author_id}
    result = await session.execute(text("""
        INSERT INTO public."Relatório"
            (id_discente, id_autor, resumo_demanda, demanda_apresentada, status,
             data_abertura, data_atualizacao, tipo_relatorio, atividade_disciplina,
             acompanhamento_continuado, observacao, estrategia_adotada, resultado_observado)
        VALUES
            (:discente_id, :author_id, :title, :description, 'ABERTO',
             NOW(), NOW(), :report_type, :activity, :ongoing_follow_up, :notes, :adopted_strategy, :observed_result)
        RETURNING id_relatorio
    """), parameters)
    report_id = result.scalar_one()
    if categories:
        await session.execute(text("""
            INSERT INTO public."RelatorioCategoria" (id_relatorio, id_categoria, detalhe_objetivo)
            VALUES (:report_id, :category_id, :detail)
        """), [{"report_id": report_id, "category_id": item["id"], "detail": item["detail"]} for item in categories])
    report = await get_relatorio_or_404(session, report_id)
    await registrar(session, profile, "RELATORIO", report_id, "Adição de relatório")
    await session.commit()
    return report


@router.put(
    "/relatorios/{relatorio_id}", response_model=RelatorioResponse,
    summary="Editar relatório (RF09)",
    responses={404: {"description": "Relatório não encontrado"}, 409: {"description": "Conflito de versão, tipo ou cancelamento"}},
)
async def update_relatorio(
    data: RelatorioUpdate,
    relatorio_id: int = Path(ge=1, le=9223372036854775807),
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> RelatorioResponse:
    """Atualiza um relatório sem permitir troca de tipo nem sobrescrita de versão."""
    current = await get_relatorio_or_404(session, relatorio_id, for_update=True)
    require_current_report(current, data.expected_updated_at)
    if current.report_type != data.report_type.value:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Não é permitido mudar o tipo de um relatório existente.")
    categories = await validate_categories(session, data.categories, existing_ids={item.id for item in current.categories})
    await session.execute(text("""
        UPDATE public."Relatório"
        SET resumo_demanda = :title, demanda_apresentada = :description,
            atividade_disciplina = :activity, acompanhamento_continuado = :ongoing_follow_up,
            observacao = :notes, estrategia_adotada = :adopted_strategy,
            resultado_observado = :observed_result, data_atualizacao = clock_timestamp()
        WHERE id_relatorio = :id
    """), {**report_parameters(data, categories), "id": relatorio_id})
    await session.execute(text('DELETE FROM public."RelatorioCategoria" WHERE id_relatorio = :id'), {"id": relatorio_id})
    if categories:
        await session.execute(text("""
            INSERT INTO public."RelatorioCategoria" (id_relatorio, id_categoria, detalhe_objetivo)
            VALUES (:report_id, :category_id, :detail)
        """), [{"report_id": relatorio_id, "category_id": item["id"], "detail": item["detail"]} for item in categories])
    updated = await get_relatorio_or_404(session, relatorio_id)
    await registrar(session, profile, "RELATORIO", relatorio_id, "Alteração de relatório")
    await session.commit()
    return updated


@router.post(
    "/relatorios/{relatorio_id}/cancelamento", response_model=RelatorioResponse,
    summary="Cancelar relatório sem apagar o registro (RF10)",
    responses={404: {"description": "Relatório não encontrado"}, 409: {"description": "Relatório alterado ou já cancelado"}},
)
async def cancel_relatorio(
    data: RelatorioCancel,
    relatorio_id: int = Path(ge=1, le=9223372036854775807),
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> RelatorioResponse:
    """Cancela o relatório preservando o registro e identificando o responsável."""
    current = await get_relatorio_or_404(session, relatorio_id, for_update=True)
    require_current_report(current, data.expected_updated_at)
    actor_id = await get_profile_id(session, profile)
    await session.execute(text("""
        WITH instante AS (SELECT clock_timestamp() AS agora)
        UPDATE public."Relatório" SET status = 'CANCELADO', data_cancelamento = instante.agora,
            id_cancelado_por = :actor_id, data_atualizacao = instante.agora
        FROM instante WHERE id_relatorio = :id
    """), {"id": relatorio_id, "actor_id": actor_id})
    cancelled = await get_relatorio_or_404(session, relatorio_id)
    await registrar(session, profile, "RELATORIO", relatorio_id, "Cancelamento de relatório")
    await session.commit()
    return cancelled


@router.get("/relatorios/{relatorio_id}/historico", response_model=HistoricoResponse)
async def historico_relatorio(
    relatorio_id: int = Path(ge=1, le=9223372036854775807),
    page: int = Query(default=1, ge=1), page_size: int = Query(default=10, ge=1, le=100),
    profile: ProfileResponse = Depends(get_authorized_profile),
    session: AsyncSession = Depends(get_db_session),
) -> HistoricoResponse:
    """Consulta as operações auditadas para um relatório específico."""
    await get_relatorio_or_404(session, relatorio_id)
    return await consultar(session, "RELATORIO", relatorio_id, page, page_size)
