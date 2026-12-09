from arvectum_data import (
    RawAsset,
    Evidence,
    Candidate,
    FieldSpec,
    RecordBoundary,
    RecordProviderResult,
    make_record_id,
    AttributeProvider,
    MultiRecordExtractionEngine,
)
from .sibur_parser import parse_page, page_url


class SiburRecordProvider:
    name = "sibur_public"

    def __init__(self, body: bytes, page: int):
        self.parsed = parse_page(body, page)

    def parent(self):
        p = self.parsed
        return RawAsset(
            asset_id="sibur_public:" + p.sha256,
            source_url=page_url(p.page),
            metadata={
                "source_sha256": p.sha256,
                "page": p.page,
                "last_page": p.last_page,
                "verification": "PUBLIC_SNAPSHOT_ONLY",
            },
        )

    def records(self, asset, fields):
        if asset != self.parent():
            raise ValueError("parent mismatch")
        result = []
        for ordinal, row in enumerate(self.parsed.records):
            ref = f"page:{self.parsed.page}/row:{row['source_row']}"
            rid = make_record_id(asset.asset_id, self.name, ref)
            meta = dict(asset.metadata)
            child = RawAsset(
                asset_id=rid,
                source_url=asset.source_url,
                attributes=dict(row),
                metadata=meta,
            )
            result.append(
                RecordBoundary(
                    record_id=rid,
                    asset=child,
                    provider=self.name,
                    source_ref=ref,
                    ordinal=ordinal,
                    confidence=1.0,
                    evidence=(
                        Evidence(
                            kind="source_registry_row",
                            source_ref=ref,
                            metadata=meta,
                        ),
                    ),
                    metadata=meta,
                )
            )
        return RecordProviderResult(records=tuple(result))


class SiburAttributeProvider(AttributeProvider):
    """Preserve explicitly observed empty optional strings, not absent values."""

    def candidates(self, asset, fields):
        result = list(super().candidates(asset, fields))
        for field in fields:
            key = field.key
            if not field.required and key in asset.attributes and asset.attributes[key] == "":
                result.append(
                    Candidate(
                        field_key=key,
                        value="",
                        confidence=0.95,
                        provider=self.name,
                        evidence=(
                            Evidence(
                                kind="source_observed_empty",
                                source_ref=key,
                                metadata=dict(asset.metadata),
                            ),
                        ),
                    )
                )
        return result


def extract_page(body, page):
    provider = SiburRecordProvider(body, page)
    fields = tuple(
        FieldSpec(k, required=k in {"external_id", "title"}) for k in provider.parsed.records[0]
    )
    engine = MultiRecordExtractionEngine(
        (provider,),
        (SiburAttributeProvider({f.key: f.key for f in fields}),),
    )
    return engine.extract(provider.parent(), fields)
