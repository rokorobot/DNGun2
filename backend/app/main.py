from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from . import models as _models  # noqa: F401 - registers SQLAlchemy models.
from .database import create_session_factory
from .learning import (
    calculate_alpha_signal_performance,
    calculate_learning_summary,
    calculate_signal_performance,
    render_learning_markdown,
)
from .radar import RateLimiter, fetch_gdelt
from .radar_service import RadarError, RadarService
from .hypothesis_assist import (
    MAX_PROMPT_EVIDENCE,
    PROVIDER as ASSIST_PROVIDER,
    AssistResponseError,
    build_assist_prompt,
    parse_assist_response,
)
from .hypothesis_generator import generate_acquisition_hypothesis, select_cited_evidence
from .offer_intelligence import generate_offer_hypothesis
from .offer_fit import calculate_offer_prospect_fit
from .offer_llm import DEFAULT_MODEL, generate_llm_offer_evaluation
from .repository import HypothesisGovernanceError, Repository, RepositoryConflictError
from .reporting import (
    build_campaign_intelligence_report,
    render_campaign_intelligence_markdown,
)
from .authority_engine import AuthorityScoringEngine
from .rules import RuleRegistry, RuleRegistryError
from .schemas import (
    AcquisitionHypothesis,
    AcquisitionHypothesisDetail,
    HypothesisApproval,
    OpportunityAccept,
    PortfolioImport,
    RadarScanRequest,
    WatchProfileUpdate,
    HypothesisAssistPrompt,
    HypothesisAssistSubmit,
    HypothesisCreate,
    HypothesisDraftUpdate,
    HypothesisEvidenceLinkCreate,
    HypothesisGenerateRequest,
    HypothesisRejection,
    HypothesisSource,
    HypothesisSupersede,
    AlphaSignal,
    AlphaSignalCreate,
    CampaignBatch,
    CampaignBatchCreate,
    CampaignBatchProspect,
    CampaignOutcome,
    CampaignOutcomeCreate,
    CampaignIntelligenceReport,
    ConfidenceUpdate,
    ConfidenceUpdateCreate,
    EvidenceEntry,
    EvidenceEntryCreate,
    LearningSummaryRead,
    Offer,
    OfferCreate,
    OfferEvaluationMode,
    OfferEvaluationProposal,
    OfferEvaluationRequest,
    OfferIntelligenceProfile,
    OfferProposalReview,
    OfferProspectFit,
    Prospect,
    ProspectAlphaSignal,
    ProspectAlphaSignalCreate,
    ProspectCreate,
    ProspectScore,
    ProspectScoreRead,
    Signal,
    SignalCreate,
    AlphaSignalPerformanceRead,
    SignalPerformanceRead,
    SegmentRegistry,
    SegmentRegistryCreate,
    DecisionMaker,
    DecisionMakerCreate,
    ContactPath,
    ContactPathCreate,
)
from .scoring_engine import ScoringEngine


def create_app(
    db_path: Path | None = None,
    *,
    radar_fetch: Callable[..., list[dict]] | None = None,
    radar_interval: float | None = None,
) -> FastAPI:
    app = FastAPI(title="DNGun Prospect Intelligence API", version="0.1.0")
    session_factory = create_session_factory(db_path)

    def get_session() -> Session:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    def get_repository(session: Session = Depends(get_session)) -> Repository:
        return Repository(session)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/rules")
    def get_rules() -> dict:
        return load_rules().all_rules()

    @app.get("/rules/score-bands")
    def get_score_bands() -> list[dict]:
        return load_rules().score_bands()

    @app.get("/rules/alpha-signals")
    def get_alpha_signal_rules() -> list[dict]:
        return load_rules().alpha_signals()

    @app.get("/rules/signal-taxonomy")
    def get_signal_taxonomy() -> list[dict]:
        return load_rules().signal_taxonomy()

    @app.get("/rules/disqualifiers")
    def get_disqualifiers() -> list[dict]:
        return load_rules().disqualifiers()

    @app.post("/segments", response_model=SegmentRegistry, status_code=201)
    def create_segment(
        data: SegmentRegistryCreate,
        repository: Repository = Depends(get_repository),
    ) -> SegmentRegistry:
        try:
            return repository.create_segment_registry_entry(data)
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/segments", response_model=list[SegmentRegistry])
    def list_segments(
        repository: Repository = Depends(get_repository),
    ) -> list[SegmentRegistry]:
        return repository.list_segments()

    @app.post("/prospects", response_model=Prospect, status_code=201)
    def create_prospect(
        data: ProspectCreate,
        repository: Repository = Depends(get_repository),
    ) -> Prospect:
        try:
            return repository.create_prospect(data)
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/prospects", response_model=list[Prospect])
    def list_prospects(repository: Repository = Depends(get_repository)) -> list[Prospect]:
        return repository.list_prospects()

    @app.get("/prospects/{prospect_id}", response_model=Prospect)
    def get_prospect(
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> Prospect:
        prospect = repository.get_prospect(prospect_id)
        if prospect is None:
            raise HTTPException(status_code=404, detail="Prospect not found")
        return prospect

    @app.post("/prospects/{prospect_id}/signals", response_model=Signal, status_code=201)
    def create_signal(
        prospect_id: str,
        data: SignalCreate,
        repository: Repository = Depends(get_repository),
    ) -> Signal:
        require_prospect(repository, prospect_id)
        return repository.create_signal(prospect_id, data)

    @app.get("/prospects/{prospect_id}/signals", response_model=list[Signal])
    def list_signals(
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[Signal]:
        require_prospect(repository, prospect_id)
        return repository.list_signals(prospect_id)

    @app.post("/alpha-signals", response_model=AlphaSignal, status_code=201)
    def create_alpha_signal(
        data: AlphaSignalCreate,
        repository: Repository = Depends(get_repository),
    ) -> AlphaSignal:
        try:
            return repository.create_alpha_signal(data)
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/alpha-signals", response_model=list[AlphaSignal])
    def list_alpha_signals(
        repository: Repository = Depends(get_repository),
    ) -> list[AlphaSignal]:
        return repository.list_alpha_signals()

    @app.post(
        "/prospects/{prospect_id}/alpha-signals/{alpha_signal_id}",
        response_model=ProspectAlphaSignal,
        status_code=201,
    )
    def assign_alpha_signal(
        prospect_id: str,
        alpha_signal_id: str,
        data: ProspectAlphaSignalCreate | None = None,
        repository: Repository = Depends(get_repository),
    ) -> ProspectAlphaSignal:
        require_prospect(repository, prospect_id)
        require_alpha_signal(repository, alpha_signal_id)
        try:
            return repository.assign_alpha_signal(
                prospect_id,
                alpha_signal_id,
                data or ProspectAlphaSignalCreate(),
            )
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get(
        "/prospects/{prospect_id}/alpha-signals",
        response_model=list[ProspectAlphaSignal],
    )
    def list_prospect_alpha_signals(
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[ProspectAlphaSignal]:
        require_prospect(repository, prospect_id)
        return repository.list_prospect_alpha_signals(prospect_id)

    @app.post("/prospects/{prospect_id}/score", response_model=ProspectScore)
    def calculate_score(
        prospect_id: str,
        persist: bool = Query(default=True),
        repository: Repository = Depends(get_repository),
    ) -> ProspectScore:
        require_prospect(repository, prospect_id)
        score = ScoringEngine().calculate(
            prospect_id=prospect_id,
            signals=repository.list_signals(prospect_id),
            alpha_signals=repository.list_alpha_signals_for_prospect(prospect_id),
        )
        return repository.save_score(score) if persist else score

    @app.get("/prospects/{prospect_id}/scores", response_model=list[ProspectScoreRead])
    def list_scores(
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[ProspectScoreRead]:
        require_prospect(repository, prospect_id)
        return repository.list_scores(prospect_id)

    @app.get("/scores/{score_id}", response_model=ProspectScoreRead)
    def get_score(
        score_id: str,
        repository: Repository = Depends(get_repository),
    ) -> ProspectScoreRead:
        score = repository.get_score(score_id)
        if score is None:
            raise HTTPException(status_code=404, detail="Score not found")
        return score

    @app.get("/prospects/{prospect_id}/decision-makers", response_model=list[DecisionMaker])
    def list_decision_makers(
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[DecisionMaker]:
        require_prospect(repository, prospect_id)
        return repository.list_decision_makers(prospect_id)

    @app.post("/prospects/{prospect_id}/decision-makers", response_model=DecisionMaker, status_code=201)
    def create_decision_maker(
        prospect_id: str,
        data: DecisionMakerCreate,
        repository: Repository = Depends(get_repository),
    ) -> DecisionMaker:
        require_prospect(repository, prospect_id)
        rules = load_rules()
        score, rationale = AuthorityScoringEngine(rules).calculate(data.role)
        return repository.create_decision_maker(prospect_id, data, score, rationale)

    @app.put("/decision-makers/{decision_maker_id}", response_model=DecisionMaker)
    def update_decision_maker(
        decision_maker_id: str,
        data: DecisionMakerCreate,
        repository: Repository = Depends(get_repository),
    ) -> DecisionMaker:
        dm = repository.get_decision_maker(decision_maker_id)
        if dm is None:
            raise HTTPException(status_code=404, detail="Decision maker not found")
        rules = load_rules()
        score, rationale = AuthorityScoringEngine(rules).calculate(data.role)
        updated = repository.update_decision_maker(decision_maker_id, data, score, rationale)
        if updated is None:
            raise HTTPException(status_code=404, detail="Decision maker not found")
        return updated

    @app.delete("/decision-makers/{decision_maker_id}", status_code=204)
    def delete_decision_maker(
        decision_maker_id: str,
        repository: Repository = Depends(get_repository),
    ) -> None:
        deleted = repository.delete_decision_maker(decision_maker_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Decision maker not found")

    @app.get("/decision-makers/{decision_maker_id}/contact-paths", response_model=list[ContactPath])
    def list_contact_paths(
        decision_maker_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[ContactPath]:
        dm = repository.get_decision_maker(decision_maker_id)
        if dm is None:
            raise HTTPException(status_code=404, detail="Decision maker not found")
        return repository.list_contact_paths(decision_maker_id)

    @app.post("/decision-makers/{decision_maker_id}/contact-paths", response_model=ContactPath, status_code=201)
    def create_contact_path(
        decision_maker_id: str,
        data: ContactPathCreate,
        repository: Repository = Depends(get_repository),
    ) -> ContactPath:
        dm = repository.get_decision_maker(decision_maker_id)
        if dm is None:
            raise HTTPException(status_code=404, detail="Decision maker not found")
        return repository.create_contact_path(decision_maker_id, data)

    @app.put("/contact-paths/{contact_path_id}", response_model=ContactPath)
    def update_contact_path(
        contact_path_id: str,
        data: ContactPathCreate,
        repository: Repository = Depends(get_repository),
    ) -> ContactPath:
        path = repository.get_contact_path(contact_path_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Contact path not found")
        updated = repository.update_contact_path(contact_path_id, data)
        if updated is None:
            raise HTTPException(status_code=404, detail="Contact path not found")
        return updated

    @app.delete("/contact-paths/{contact_path_id}", status_code=204)
    def delete_contact_path(
        contact_path_id: str,
        repository: Repository = Depends(get_repository),
    ) -> None:
        deleted = repository.delete_contact_path(contact_path_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Contact path not found")

    @app.post("/campaign-batches", response_model=CampaignBatch, status_code=201)
    def create_campaign_batch(
        data: CampaignBatchCreate,
        repository: Repository = Depends(get_repository),
    ) -> CampaignBatch:
        return repository.create_campaign_batch(data)

    @app.get("/campaign-batches", response_model=list[CampaignBatch])
    def list_campaign_batches(
        repository: Repository = Depends(get_repository),
    ) -> list[CampaignBatch]:
        return repository.list_campaign_batches()

    @app.post(
        "/campaign-batches/{campaign_batch_id}/prospects/{prospect_id}",
        response_model=CampaignBatchProspect,
        status_code=201,
    )
    def add_prospect_to_campaign_batch(
        campaign_batch_id: str,
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> CampaignBatchProspect:
        require_campaign_batch(repository, campaign_batch_id)
        require_prospect(repository, prospect_id)
        try:
            return repository.add_prospect_to_campaign_batch(campaign_batch_id, prospect_id)
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get(
        "/campaign-batches/{campaign_batch_id}/prospects",
        response_model=list[CampaignBatchProspect],
    )
    def list_campaign_batch_prospects(
        campaign_batch_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[CampaignBatchProspect]:
        require_campaign_batch(repository, campaign_batch_id)
        return repository.list_campaign_batch_prospects(campaign_batch_id)

    @app.post("/campaign-outcomes", response_model=CampaignOutcome, status_code=201)
    def create_campaign_outcome(
        data: CampaignOutcomeCreate,
        repository: Repository = Depends(get_repository),
    ) -> CampaignOutcome:
        require_campaign_batch(repository, data.campaign_batch_id)
        require_prospect(repository, data.prospect_id)
        if not repository.campaign_batch_contains_prospect(
            data.campaign_batch_id, data.prospect_id
        ):
            raise HTTPException(
                status_code=400,
                detail="Prospect must belong to campaign batch before recording outcome",
            )
        return repository.create_campaign_outcome(data)

    @app.put("/campaign-outcomes/{campaign_outcome_id}", response_model=CampaignOutcome)
    def update_campaign_outcome(
        campaign_outcome_id: str,
        data: CampaignOutcomeCreate,
        repository: Repository = Depends(get_repository),
    ) -> CampaignOutcome:
        if repository.get_campaign_outcome(campaign_outcome_id) is None:
            raise HTTPException(status_code=404, detail="Campaign outcome not found")
        require_campaign_batch(repository, data.campaign_batch_id)
        require_prospect(repository, data.prospect_id)
        if not repository.campaign_batch_contains_prospect(
            data.campaign_batch_id, data.prospect_id
        ):
            raise HTTPException(
                status_code=400,
                detail="Prospect must belong to campaign batch before recording outcome",
            )
        outcome = repository.update_campaign_outcome(campaign_outcome_id, data)
        assert outcome is not None
        return outcome

    @app.get("/campaign-outcomes", response_model=list[CampaignOutcome])
    def list_campaign_outcomes(
        campaign_batch_id: str | None = None,
        repository: Repository = Depends(get_repository),
    ) -> list[CampaignOutcome]:
        if campaign_batch_id:
            require_campaign_batch(repository, campaign_batch_id)
        return repository.list_campaign_outcomes(campaign_batch_id)

    @app.post("/evidence-entries", response_model=EvidenceEntry, status_code=201)
    def create_evidence_entry(
        data: EvidenceEntryCreate,
        repository: Repository = Depends(get_repository),
    ) -> EvidenceEntry:
        return repository.create_evidence_entry(data)

    @app.get("/evidence-entries", response_model=list[EvidenceEntry])
    def list_evidence_entries(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        repository: Repository = Depends(get_repository),
    ) -> list[EvidenceEntry]:
        return repository.list_evidence_entries(pdm_code=pdm_code, offer_id=offer_id)

    @app.post("/confidence-updates", response_model=ConfidenceUpdate, status_code=201)
    def create_confidence_update(
        data: ConfidenceUpdateCreate,
        repository: Repository = Depends(get_repository),
    ) -> ConfidenceUpdate:
        if data.evidence_entry_id:
            require_evidence_entry(repository, data.evidence_entry_id)
        return repository.create_confidence_update(data)

    @app.get("/confidence-updates", response_model=list[ConfidenceUpdate])
    def list_confidence_updates(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        repository: Repository = Depends(get_repository),
    ) -> list[ConfidenceUpdate]:
        return repository.list_confidence_updates(pdm_code=pdm_code, offer_id=offer_id)

    @app.get("/reports/campaign-intelligence", response_model=CampaignIntelligenceReport)
    def get_campaign_intelligence_report(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> CampaignIntelligenceReport:
        return build_campaign_intelligence_report(session, pdm_code=pdm_code, offer_id=offer_id)

    @app.get("/reports/campaign-intelligence.md", response_class=PlainTextResponse)
    def export_campaign_intelligence_report(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> str:
        report = build_campaign_intelligence_report(session, pdm_code=pdm_code, offer_id=offer_id)
        return render_campaign_intelligence_markdown(report)

    @app.get("/learning/signals", response_model=list[SignalPerformanceRead])
    def get_signal_learning(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> list[SignalPerformanceRead]:
        return calculate_signal_performance(session, pdm_code=pdm_code, offer_id=offer_id)

    @app.get("/learning/alpha-signals", response_model=list[AlphaSignalPerformanceRead])
    def get_alpha_signal_learning(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> list[AlphaSignalPerformanceRead]:
        return calculate_alpha_signal_performance(session, pdm_code=pdm_code, offer_id=offer_id)

    @app.get("/learning/summary", response_model=LearningSummaryRead)
    def get_learning_summary(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> LearningSummaryRead:
        return calculate_learning_summary(session, pdm_code=pdm_code, offer_id=offer_id)

    @app.get("/learning/report.md", response_class=PlainTextResponse)
    def export_learning_report(
        pdm_code: str | None = Query(default=None),
        offer_id: str | None = Query(default=None),
        session: Session = Depends(get_session),
    ) -> str:
        return render_learning_markdown(calculate_learning_summary(session, pdm_code=pdm_code, offer_id=offer_id))

    @app.post("/offers", response_model=Offer, status_code=201)
    def create_offer(
        data: OfferCreate,
        repository: Repository = Depends(get_repository),
    ) -> Offer:
        try:
            return repository.create_offer(data)
        except RepositoryConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/offers", response_model=list[Offer])
    def list_offers(repository: Repository = Depends(get_repository)) -> list[Offer]:
        return repository.list_offers()

    @app.get("/offers/{offer_id}", response_model=Offer)
    def get_offer(
        offer_id: str,
        repository: Repository = Depends(get_repository),
    ) -> Offer:
        offer = repository.get_offer(offer_id)
        if offer is None:
            raise HTTPException(status_code=404, detail="Offer not found")
        return offer

    @app.post(
        "/offers/{offer_id}/evaluate",
        response_model=OfferEvaluationProposal,
        status_code=201,
    )
    def evaluate_offer(
        offer_id: str,
        data: OfferEvaluationRequest,
        repository: Repository = Depends(get_repository),
    ) -> OfferEvaluationProposal:
        offer = require_offer(repository, offer_id)
        provider = "deterministic"
        model_name = None
        proposal = _deterministic_offer_proposal(offer.name)
        if data.mode == OfferEvaluationMode.LLM_ASSISTED:
            llm_proposal = generate_llm_offer_evaluation(offer.name)
            if llm_proposal:
                proposal = _normalize_llm_offer_proposal(llm_proposal)
                provider = "openai"
                model_name = DEFAULT_MODEL
        return repository.create_offer_evaluation_proposal(
            offer_id=offer.id,
            provider=provider,
            model_name=model_name,
            mode=data.mode.value,
            raw_domain=offer.name,
            normalized_domain=_normalize_domain(offer.name),
            proposal=proposal,
        )

    @app.get(
        "/offers/{offer_id}/proposals",
        response_model=list[OfferEvaluationProposal],
    )
    def list_offer_proposals(
        offer_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[OfferEvaluationProposal]:
        require_offer(repository, offer_id)
        return repository.list_offer_proposals(offer_id)

    @app.get(
        "/offers/{offer_id}/proposals/{proposal_id}",
        response_model=OfferEvaluationProposal,
    )
    def get_offer_proposal(
        offer_id: str,
        proposal_id: str,
        repository: Repository = Depends(get_repository),
    ) -> OfferEvaluationProposal:
        require_offer(repository, offer_id)
        proposal = repository.get_offer_proposal(offer_id, proposal_id)
        if proposal is None:
            raise HTTPException(status_code=404, detail="Offer proposal not found")
        return proposal

    @app.post(
        "/offers/{offer_id}/proposals/{proposal_id}/approve",
        response_model=OfferIntelligenceProfile,
    )
    def approve_offer_proposal(
        offer_id: str,
        proposal_id: str,
        data: OfferProposalReview | None = None,
        repository: Repository = Depends(get_repository),
    ) -> OfferIntelligenceProfile:
        require_offer(repository, offer_id)
        profile = repository.approve_offer_proposal(
            offer_id, proposal_id, data.review_notes if data else None
        )
        if profile is None:
            raise HTTPException(status_code=409, detail="Offer proposal cannot be approved")
        return profile

    @app.post(
        "/offers/{offer_id}/proposals/{proposal_id}/reject",
        response_model=OfferEvaluationProposal,
    )
    def reject_offer_proposal(
        offer_id: str,
        proposal_id: str,
        data: OfferProposalReview | None = None,
        repository: Repository = Depends(get_repository),
    ) -> OfferEvaluationProposal:
        require_offer(repository, offer_id)
        proposal = repository.reject_offer_proposal(
            offer_id, proposal_id, data.review_notes if data else None
        )
        if proposal is None:
            raise HTTPException(status_code=404, detail="Offer proposal not found")
        return proposal

    @app.get(
        "/offers/{offer_id}/intelligence-profile",
        response_model=OfferIntelligenceProfile,
    )
    def get_offer_intelligence_profile(
        offer_id: str,
        repository: Repository = Depends(get_repository),
    ) -> OfferIntelligenceProfile:
        require_offer(repository, offer_id)
        profile = repository.get_offer_intelligence_profile(offer_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Offer intelligence profile not found")
        return profile

    @app.post(
        "/offers/{offer_id}/fit/prospects",
        response_model=list[OfferProspectFit],
    )
    def calculate_offer_prospect_fits(
        offer_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[OfferProspectFit]:
        require_offer(repository, offer_id)
        profile = repository.get_offer_intelligence_profile(offer_id)
        if profile is None:
            raise HTTPException(status_code=409, detail="Approved offer profile required")
        rules = load_rules()
        fits = [
            calculate_offer_prospect_fit(
                offer_profile=profile,
                prospect=prospect,
                signals=repository.list_signals(prospect.id),
                rules=rules,
            )
            for prospect in repository.list_prospects()
        ]
        return repository.replace_offer_prospect_fits(offer_id, fits)

    @app.get(
        "/offers/{offer_id}/fit/prospects",
        response_model=list[OfferProspectFit],
    )
    def list_offer_prospect_fits(
        offer_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[OfferProspectFit]:
        require_offer(repository, offer_id)
        return repository.list_offer_prospect_fits(offer_id)

    # ------------------------------------------------------------------
    # Acquisition hypotheses (MVP 1.3A-3). Every rule lives in the
    # repository; routes only resolve 404s and map governance errors to 409.
    # ------------------------------------------------------------------

    @app.post(
        "/offers/{offer_id}/prospects/{prospect_id}/hypotheses",
        response_model=AcquisitionHypothesis,
        status_code=201,
    )
    def create_hypothesis(
        offer_id: str,
        prospect_id: str,
        data: HypothesisCreate,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesis:
        require_offer(repository, offer_id)
        require_prospect(repository, prospect_id)
        require_hypothesis_refs(repository, data.decision_maker_id, data.refines_hypothesis_id)
        model = governed(
            lambda: repository.create_hypothesis(
                offer_id,
                prospect_id,
                data.statement,
                HypothesisSource.HUMAN.value,
                decision_maker_id=data.decision_maker_id,
                refines_hypothesis_id=data.refines_hypothesis_id,
                recipient_framing=data.recipient_framing,
            )
        )
        return hypothesis_read(model)

    @app.post(
        "/offers/{offer_id}/prospects/{prospect_id}/hypotheses/generate",
        response_model=AcquisitionHypothesisDetail,
        status_code=201,
    )
    def generate_hypothesis(
        offer_id: str,
        prospect_id: str,
        data: HypothesisGenerateRequest | None = None,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        data = data or HypothesisGenerateRequest()
        ctx = hypothesis_context(repository, offer_id, prospect_id, data.decision_maker_id)
        require_hypothesis_refs(repository, None, data.refines_hypothesis_id)
        draft = generate_acquisition_hypothesis(
            offer_id=offer_id,
            cited_evidence=select_cited_evidence(
                ctx["evidence"], offer_id=offer_id, prospect_pdm_code=ctx["pdm_code"]
            ),
            **ctx["draft_inputs"],
        )
        model = governed(
            lambda: repository.create_hypothesis(
                offer_id,
                prospect_id,
                draft["statement"],
                HypothesisSource.DETERMINISTIC.value,
                decision_maker_id=data.decision_maker_id,
                refines_hypothesis_id=data.refines_hypothesis_id,
                recipient_framing=draft["recipient_framing"],
                provider="deterministic",
            )
        )
        for evidence_entry_id, note in draft["evidence_links"]:
            governed(lambda: repository.attach_evidence(model.id, evidence_entry_id, note))
        return hypothesis_detail(repository, model)

    @app.get(
        "/offers/{offer_id}/prospects/{prospect_id}/hypotheses/assist-prompt",
        response_model=HypothesisAssistPrompt,
    )
    def get_hypothesis_assist_prompt(
        offer_id: str,
        prospect_id: str,
        decision_maker_id: str | None = Query(default=None),
        repository: Repository = Depends(get_repository),
    ) -> HypothesisAssistPrompt:
        ctx = hypothesis_context(repository, offer_id, prospect_id, decision_maker_id)
        evidence = assist_evidence(ctx, offer_id)
        return HypothesisAssistPrompt(
            prompt=build_assist_prompt(evidence=evidence, **ctx["draft_inputs"]),
            evidence_ids=[entry.id for entry in evidence],
        )

    @app.post(
        "/offers/{offer_id}/prospects/{prospect_id}/hypotheses/assist",
        response_model=AcquisitionHypothesisDetail,
        status_code=201,
    )
    def submit_hypothesis_assist(
        offer_id: str,
        prospect_id: str,
        data: HypothesisAssistSubmit,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        ctx = hypothesis_context(repository, offer_id, prospect_id, data.decision_maker_id)
        require_hypothesis_refs(repository, None, data.refines_hypothesis_id)
        try:
            answer = parse_assist_response(data.response)
        except AssistResponseError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        # The AI may cite only evidence that was offered to it and is still ACTIVE.
        allowed = {entry.id for entry in assist_evidence(ctx, offer_id)}
        unknown = [i for i in answer["evidence_ids"] if i not in allowed]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Answer cites evidence outside the allowed set: {', '.join(unknown)}",
            )
        model = governed(
            lambda: repository.create_hypothesis(
                offer_id,
                prospect_id,
                answer["statement"],
                HypothesisSource.LLM_ASSISTED.value,
                decision_maker_id=data.decision_maker_id,
                refines_hypothesis_id=data.refines_hypothesis_id,
                recipient_framing=answer["recipient_framing"],
                provider=ASSIST_PROVIDER,
                model_name=data.model,
            )
        )
        for evidence_entry_id in answer["evidence_ids"]:
            governed(
                lambda: repository.attach_evidence(
                    model.id, evidence_entry_id, "Cited by AI-assisted draft (pasted answer)."
                )
            )
        return hypothesis_detail(repository, model)

    @app.get(
        "/offers/{offer_id}/prospects/{prospect_id}/hypotheses",
        response_model=list[AcquisitionHypothesis],
    )
    def list_hypotheses(
        offer_id: str,
        prospect_id: str,
        repository: Repository = Depends(get_repository),
    ) -> list[AcquisitionHypothesis]:
        require_offer(repository, offer_id)
        require_prospect(repository, prospect_id)
        return [hypothesis_read(m) for m in repository.list_hypotheses(offer_id, prospect_id)]

    @app.get("/hypotheses/{hypothesis_id}", response_model=AcquisitionHypothesisDetail)
    def get_hypothesis(
        hypothesis_id: str,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        return hypothesis_detail(repository, require_hypothesis(repository, hypothesis_id))

    @app.put("/hypotheses/{hypothesis_id}", response_model=AcquisitionHypothesis)
    def update_hypothesis(
        hypothesis_id: str,
        data: HypothesisDraftUpdate,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesis:
        require_hypothesis(repository, hypothesis_id)
        changes = {field: getattr(data, field) for field in data.model_fields_set}
        if changes.get("statement", "") is None:
            raise HTTPException(status_code=422, detail="Hypothesis statement must not be null")
        model = governed(lambda: repository.update_draft_hypothesis(hypothesis_id, **changes))
        return hypothesis_read(model)

    @app.post(
        "/hypotheses/{hypothesis_id}/evidence/{evidence_entry_id}",
        response_model=AcquisitionHypothesisDetail,
        status_code=201,
    )
    def attach_hypothesis_evidence(
        hypothesis_id: str,
        evidence_entry_id: str,
        data: HypothesisEvidenceLinkCreate | None = None,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        model = require_hypothesis(repository, hypothesis_id)
        require_evidence_entry(repository, evidence_entry_id)
        governed(
            lambda: repository.attach_evidence(
                hypothesis_id, evidence_entry_id, data.note if data else None
            )
        )
        return hypothesis_detail(repository, model)

    @app.delete(
        "/hypotheses/{hypothesis_id}/evidence/{evidence_entry_id}",
        response_model=AcquisitionHypothesisDetail,
    )
    def detach_hypothesis_evidence(
        hypothesis_id: str,
        evidence_entry_id: str,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        model = require_hypothesis(repository, hypothesis_id)
        governed(lambda: repository.detach_evidence(hypothesis_id, evidence_entry_id))
        return hypothesis_detail(repository, model)

    @app.post("/hypotheses/{hypothesis_id}/propose", response_model=AcquisitionHypothesisDetail)
    def propose_hypothesis(
        hypothesis_id: str,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        require_hypothesis(repository, hypothesis_id)
        model = governed(lambda: repository.propose_hypothesis(hypothesis_id))
        return hypothesis_detail(repository, model)

    @app.post("/hypotheses/{hypothesis_id}/approve", response_model=AcquisitionHypothesisDetail)
    def approve_hypothesis(
        hypothesis_id: str,
        data: HypothesisApproval | None = None,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        require_hypothesis(repository, hypothesis_id)
        data = data or HypothesisApproval()
        model = governed(
            lambda: repository.approve_hypothesis(
                hypothesis_id,
                reviewer_assessment=(
                    data.reviewer_assessment.value if data.reviewer_assessment else None
                ),
                review_notes=data.review_notes,
            )
        )
        return hypothesis_detail(repository, model)

    @app.post("/hypotheses/{hypothesis_id}/reject", response_model=AcquisitionHypothesisDetail)
    def reject_hypothesis(
        hypothesis_id: str,
        data: HypothesisRejection | None = None,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        require_hypothesis(repository, hypothesis_id)
        model = governed(
            lambda: repository.reject_hypothesis(
                hypothesis_id, review_notes=data.review_notes if data else None
            )
        )
        return hypothesis_detail(repository, model)

    @app.post("/hypotheses/{hypothesis_id}/activate", response_model=AcquisitionHypothesisDetail)
    def activate_hypothesis(
        hypothesis_id: str,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        require_hypothesis(repository, hypothesis_id)
        model = governed(lambda: repository.activate_hypothesis(hypothesis_id))
        return hypothesis_detail(repository, model)

    @app.post(
        "/hypotheses/{hypothesis_id}/supersede",
        response_model=AcquisitionHypothesisDetail,
        status_code=201,
    )
    def supersede_hypothesis(
        hypothesis_id: str,
        data: HypothesisSupersede | None = None,
        repository: Repository = Depends(get_repository),
    ) -> AcquisitionHypothesisDetail:
        require_hypothesis(repository, hypothesis_id)
        data = data or HypothesisSupersede()
        successor = governed(
            lambda: repository.supersede_hypothesis(
                hypothesis_id,
                statement=data.statement,
                recipient_framing=data.recipient_framing,
            )
        )
        return hypothesis_detail(repository, successor)


    # ------------------------------------------------------------------
    # Opportunity Radar (MVP 2.0): portfolio -> news -> matched buyers.
    # ------------------------------------------------------------------

    def get_radar(session: Session = Depends(get_session)) -> RadarService:
        limiter = RateLimiter(radar_interval) if radar_interval is not None else None
        return RadarService(session, fetch=radar_fetch or fetch_gdelt, limiter=limiter)

    def radar_call(operation):
        try:
            return operation()
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RadarError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/portfolio/import", status_code=201)
    def import_portfolio(data: PortfolioImport, radar: RadarService = Depends(get_radar)) -> dict:
        return radar.import_portfolio(data.text)

    @app.get("/portfolio")
    def list_portfolio(radar: RadarService = Depends(get_radar)) -> list[dict]:
        return radar.list_portfolio()

    @app.put("/portfolio/{offer_id}/profile")
    def update_watch_profile(
        offer_id: str, data: WatchProfileUpdate, radar: RadarService = Depends(get_radar)
    ) -> dict:
        return radar_call(
            lambda: radar.update_profile(
                offer_id, keywords=data.keywords, markets=data.markets, industry=data.industry
            )
        )

    @app.post("/radar/scan")
    def scan_radar(
        data: RadarScanRequest | None = None, radar: RadarService = Depends(get_radar)
    ) -> dict:
        return radar_call(lambda: radar.scan(data.offer_ids if data else None))

    @app.get("/opportunities")
    def list_opportunities(
        status: str | None = Query(default="NEW"),
        offer_id: str | None = Query(default=None),
        radar: RadarService = Depends(get_radar),
    ) -> list[dict]:
        return radar.list_opportunities(status=status or None, offer_id=offer_id)

    @app.post("/opportunities/{opportunity_id}/accept")
    def accept_opportunity(
        opportunity_id: str, data: OpportunityAccept, radar: RadarService = Depends(get_radar)
    ) -> dict:
        return radar_call(
            lambda: radar.accept(
                opportunity_id,
                company_name=data.company_name,
                segment=data.segment,
                website=data.website,
            )
        )

    @app.post("/opportunities/{opportunity_id}/dismiss")
    def dismiss_opportunity(opportunity_id: str, radar: RadarService = Depends(get_radar)) -> dict:
        return radar_call(lambda: radar.dismiss(opportunity_id))

    return app


def require_prospect(repository: Repository, prospect_id: str) -> Prospect:
    prospect = repository.get_prospect(prospect_id)
    if prospect is None:
        raise HTTPException(status_code=404, detail="Prospect not found")
    return prospect


def require_alpha_signal(repository: Repository, alpha_signal_id: str) -> AlphaSignal:
    alpha_signal = repository.get_alpha_signal(alpha_signal_id)
    if alpha_signal is None:
        raise HTTPException(status_code=404, detail="Alpha Signal not found")
    return alpha_signal


def require_campaign_batch(repository: Repository, campaign_batch_id: str) -> CampaignBatch:
    campaign_batch = repository.get_campaign_batch(campaign_batch_id)
    if campaign_batch is None:
        raise HTTPException(status_code=404, detail="Campaign batch not found")
    return campaign_batch


def require_evidence_entry(repository: Repository, evidence_entry_id: str) -> EvidenceEntry:
    evidence_entry = repository.get_evidence_entry(evidence_entry_id)
    if evidence_entry is None:
        raise HTTPException(status_code=404, detail="Evidence entry not found")
    return evidence_entry


def require_offer(repository: Repository, offer_id: str) -> Offer:
    offer = repository.get_offer(offer_id)
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    return offer


def hypothesis_context(
    repository: Repository,
    offer_id: str,
    prospect_id: str,
    decision_maker_id: str | None,
) -> dict:
    """Shared inputs for generated and AI-assisted hypothesis drafts."""
    offer = require_offer(repository, offer_id)
    prospect = require_prospect(repository, prospect_id)
    decision_maker = None
    if decision_maker_id:
        decision_maker = repository.get_decision_maker(decision_maker_id)
        if decision_maker is None:
            raise HTTPException(status_code=404, detail="Decision maker not found")
        if decision_maker.prospect_id != prospect_id:
            raise HTTPException(
                status_code=409, detail="Decision maker must belong to the bound prospect"
            )
    profile = repository.get_offer_intelligence_profile(offer_id)
    if profile is None:
        raise HTTPException(status_code=409, detail="Approved offer profile required")
    segment = repository.get_segment_by_code(prospect.segment)
    return {
        "evidence": repository.list_evidence_entries(),
        "pdm_code": segment.pdm_code if segment else None,
        "draft_inputs": {
            "offer_name": offer.name,
            "offer_category": profile.profile.offer_category,
            "commercial_hypothesis": profile.profile.commercial_hypothesis,
            "company_name": prospect.company_name,
            "segment": prospect.segment,
            "signals": repository.list_signals(prospect_id),
            "decision_maker": decision_maker,
        },
    }


def assist_evidence(ctx: dict, offer_id: str) -> list:
    return select_cited_evidence(
        ctx["evidence"],
        offer_id=offer_id,
        prospect_pdm_code=ctx["pdm_code"],
        limit=MAX_PROMPT_EVIDENCE,
    )


def require_hypothesis(repository: Repository, hypothesis_id: str):
    model = repository.get_hypothesis(hypothesis_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Hypothesis not found")
    return model


def require_hypothesis_refs(
    repository: Repository,
    decision_maker_id: str | None,
    refines_hypothesis_id: str | None,
) -> None:
    if decision_maker_id and repository.get_decision_maker(decision_maker_id) is None:
        raise HTTPException(status_code=404, detail="Decision maker not found")
    if refines_hypothesis_id:
        require_hypothesis(repository, refines_hypothesis_id)


def governed(operation):
    """Run a governed repository call; contract violations become 409s."""
    try:
        return operation()
    except (HypothesisGovernanceError, RepositoryConflictError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


def hypothesis_read(model) -> AcquisitionHypothesis:
    data = {
        field: getattr(model, field)
        for field in AcquisitionHypothesis.model_fields
        if field != "reasoning_confidence_explanation"
    }
    data["reasoning_confidence_explanation"] = json.loads(
        model.reasoning_confidence_explanation or "[]"
    )
    return AcquisitionHypothesis(**data)


def hypothesis_detail(repository: Repository, model) -> AcquisitionHypothesisDetail:
    repository.session.refresh(model)
    parent = (
        repository.get_hypothesis(model.refines_hypothesis_id)
        if model.refines_hypothesis_id
        else None
    )
    return AcquisitionHypothesisDetail(
        **hypothesis_read(model).model_dump(),
        evidence_links=[
            {
                "id": link.id,
                "hypothesis_id": link.hypothesis_id,
                "evidence_entry_id": link.evidence_entry_id,
                "note": link.note,
                "created_at": link.created_at,
                "evidence": EvidenceEntry.model_validate(link.evidence_entry),
            }
            for link in repository.list_hypothesis_evidence_links(model.id)
        ],
        audit_events=[
            {
                "id": event.id,
                "hypothesis_id": event.hypothesis_id,
                "event_type": event.event_type,
                "detail": json.loads(event.detail or "{}"),
                "created_at": event.created_at,
            }
            for event in repository.list_hypothesis_audit_events(model.id)
        ],
        parent=hypothesis_read(parent) if parent else None,
    )


def _deterministic_offer_proposal(domain_name: str) -> dict:
    profile = generate_offer_hypothesis(domain_name)
    category = profile["offer_category"]
    return {
        "primary_category": category,
        "confidence_score": 0.72,
        "confidence_label": "MEDIUM",
        "commercial_hypothesis": profile["commercial_hypothesis"],
        "predicted_value_range": profile["predicted_value_range"],
        "target_segments": profile["target_segments"],
        "buyer_profiles": profile["buyer_profiles"],
        "signal_profiles": profile["signal_profiles"],
        "pdm": profile["pdm"],
        "reasoning": [
            f"Domain tokens map to {category}.",
            "Evaluation is deterministic and should be reviewed by a human operator.",
            "No market data, prospect data, scraping, or company-specific claims were used.",
        ],
        "alternative_categories": _alternative_categories(category),
    }


def _normalize_llm_offer_proposal(proposal: dict) -> dict:
    return {
        "primary_category": str(proposal["primary_category"]),
        "confidence_score": float(proposal["confidence_score"]),
        "confidence_label": str(proposal["confidence_label"]),
        "commercial_hypothesis": str(proposal["commercial_hypothesis"]),
        "predicted_value_range": str(proposal["predicted_value_range"]),
        "target_segments": list(proposal.get("target_segments", [])),
        "buyer_profiles": list(proposal.get("buyer_profiles", [])),
        "signal_profiles": list(proposal.get("signal_profiles", [])),
        "pdm": dict(proposal["pdm"]),
        "reasoning": list(proposal.get("reasoning", [])),
        "alternative_categories": list(proposal.get("alternative_categories", [])),
    }


def _normalize_domain(domain_name: str) -> str:
    return domain_name.strip().replace("https://", "").replace("http://", "").split("/")[0]


def _alternative_categories(primary_category: str) -> list[str]:
    categories = [
        "Robotics Marketplace",
        "AI Workflow Product",
        "Digital Asset Portfolio",
        "Knowledge Productivity Tool",
        "Equipment Leasing Platform",
        "Domain-Led Digital Offer",
    ]
    return [category for category in categories if category != primary_category][:3]


def load_rules() -> RuleRegistry:
    try:
        return RuleRegistry()
    except RuleRegistryError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


app = create_app()
