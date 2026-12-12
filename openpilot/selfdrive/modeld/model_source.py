from __future__ import annotations

MODEL_BASE = "http://op.gitop.vip:82/egpu"

# The branch's model pin, plus every other selectable checkpoint from the catalog.
# N16 Nav is the pin (the device's stable default). The full list mirrors the
# reviewed catalog, newest first, so the picker shows a complete set even when the
# remote catalog is unreachable.
PINNED_MODEL = {
  "model_id": "comma-nav-n16-afbf2e54-52205044",
  "filename": "big_driving_tinygrad.pkl",
  "size": 822_465_506,
  "sha256": "52205044e136efb64a6a841c9b016cf35b1db81186dd0f941b62eee5ebdcde24",
  "url": "http://op.gitop.vip:82/egpu/models/n16/big_driving_tinygrad.pkl",
  "label": "N16 Nav (October 14, 2026)",
  "picker_first": True,
}

OPTIONAL_MODELS = (
  {
    "model_id": "comma-sm-2acfece9-75bfdc50",
    "filename": "big_driving_tinygrad.pkl",
    "size": 764_602_423,
    "sha256": "75bfdc505eea7aef3abd902874cb11074fd83db51540c16f94103a57960c093a",
    "url": "http://op.gitop.vip:82/egpu/models/springbock/big_driving_tinygrad.pkl",
    "label": "Springbock Model (December 08, 2026)",
  },
  {
    "model_id": "comma-im-ac0f90eb-6e683533",
    "filename": "big_driving_tinygrad.pkl",
    "size": 764_602_423,
    "sha256": "6e683533a97ada00ef202b671a6fd89e2052df1dba610770d834dd085b6977fc",
    "url": "http://op.gitop.vip:82/egpu/models/impala/big_driving_tinygrad.pkl",
    "label": "Impala Model (December 08, 2026)",
  },
  {
    "model_id": "comma-bcm-cb734f8b-ce5db70d",
    "filename": "big_driving_tinygrad.pkl",
    "size": 765_667_172,
    "sha256": "ce5db70d09a5f6063850b26f77033fd3f8a46374636031357214db8f0813250d",
    "url": "http://op.gitop.vip:82/egpu/models/behavior_conditioning/big_driving_tinygrad.pkl",
    "label": "Behavior Conditioning Model (December 08, 2026)",
  },
  {
    "model_id": "comma-wm-8c01fe6b-a6e9b1ea",
    "filename": "big_driving_tinygrad.pkl",
    "size": 764_602_423,
    "sha256": "a6e9b1ea5ce71bd41f0385d83c44d77930ad30278f7ee8bed2cb029824ecd99a",
    "url": "http://op.gitop.vip:82/egpu/models/warthog/big_driving_tinygrad.pkl",
    "label": "Warthog Model (December 02, 2026)",
  },
  {
    "model_id": "comma-etcw-driving-f50b5f1-9e405fe9",
    "filename": "big_driving_tinygrad.pkl",
    "size": 767_219_870,
    "sha256": "9e405fe98a2db567a24c951b1b537f6c4f425689c8a65eff4410f825498698a8",
    "url": "http://op.gitop.vip:82/egpu/models/etcw-driving/big_driving_tinygrad.pkl",
    "label": "ETCW Driving (November 21, 2026)",
  },
  {
    "model_id": "comma-fairy-tale-v1.1-be5faaed-e62c2ae9",
    "filename": "big_driving_tinygrad.pkl",
    "size": 764_592_225,
    "sha256": "e62c2ae933bd6d3e7a4b3c548a8b6b90ebf9aee7420bb9cbafbd2b2e1e9379bc",
    "url": "http://op.gitop.vip:82/egpu/models/fairy-tale-v1.1/big_driving_tinygrad.pkl",
    "label": "Fairy Tale Model v1.1 (November 20, 2026)",
  },
  {
    "model_id": "comma-light-speed-2-b92fc482-b4dead3e",
    "filename": "big_driving_tinygrad.pkl",
    "size": 767_228_907,
    "sha256": "b4dead3ee091d66ab002a6b8e716c26f4f79e3c931e4be5f48e017ba92f6e960",
    "url": "http://op.gitop.vip:82/egpu/models/light-speed-2/big_driving_tinygrad.pkl",
    "label": "Light Speed 2 (November 04, 2026)",
  },
  {
    "model_id": "comma-light-speed-c7cbe5de-33ba0928",
    "filename": "big_driving_tinygrad.pkl",
    "size": 790_445_184,
    "sha256": "33ba092837e85c20ead465050673d11fbac1dd17dbaebc6c9fd77e64186019a3",
    "url": "http://op.gitop.vip:82/egpu/models/light-speed/big_driving_tinygrad.pkl",
    "label": "Light Speed Model v2 (October 29, 2026)",
  },
  {
    "model_id": "comma-ffm-9fba666f-f0667cf6",
    "filename": "big_driving_tinygrad.pkl",
    "size": 775_663_355,
    "sha256": "f0667cf6cf7827db467f7a5212620b876477cfea172257dcd97e26132344a3a4",
    "url": "http://op.gitop.vip:82/egpu/models/flip-flop/big_driving_tinygrad.pkl",
    "label": "Flip Flop Model (October 23, 2026)",
  },
  {
    "model_id": "comma-ttm-e46b35b0-965bc2f7",
    "filename": "big_driving_tinygrad.pkl",
    "size": 799_941_965,
    "sha256": "965bc2f7af1b47bdbc007bca553cc79073d1c1fe41ba8b18e55c653b780b7aa8",
    "url": "http://op.gitop.vip:82/egpu/models/train-track/big_driving_tinygrad.pkl",
    "label": "Train Track Model (October 16, 2026)",
  },
  {
    "model_id": "comma-pr39087-md-v3-e86b58dc-d4c7a3fc",
    "filename": "big_driving_tinygrad.pkl",
    "size": 799_941_965,
    "sha256": "d4c7a3fcfc95813826ca871a80bea18df833aacb2eb6f5333e25a01e65b1a422",
    "url": "http://op.gitop.vip:82/egpu/models/md-v3/big_driving_tinygrad.pkl",
    "label": "Mountain Dew Model v3 (October 14, 2026)",
  },
  {
    "model_id": "comma-pr39047-mdm-v1-4bfb5340-e20cde17",
    "filename": "big_driving_tinygrad.pkl",
    "size": 799_992_777,
    "sha256": "e20cde17a9b0a397524c5f0745c5ac47393fd9db40d10f3ea928e6c1fafef4b7",
    "url": "http://op.gitop.vip:82/egpu/models/mdm-v1/big_driving_tinygrad.pkl",
    "label": "Mountain Dew Model (October 10, 2026)",
  },
  {
    "model_id": "comma-pr39037-resaction-4bfb5340-cc75858d",
    "filename": "big_driving_tinygrad.pkl",
    "size": 799_992_286,
    "sha256": "cc75858d5e007b725b6264e194da4321d7874a212dc631b8f40a215dfd172cd2",
    "url": "http://op.gitop.vip:82/egpu/models/resaction/big_driving_tinygrad.pkl",
    "label": "ResAction (October 06, 2026)",
  },
  {
    "model_id": "comma-pr38932-cinque-v3-892fc3a1-e758b96d",
    "filename": "big_driving_tinygrad.pkl",
    "size": 776_634_338,
    "sha256": "e758b96df27858ea97122d18554930d04f9f8bda417417074edfb3a72b008d0b",
    "url": "http://op.gitop.vip:82/egpu/models/cinque-v3/big_driving_tinygrad.pkl",
    "label": "Cinque Terre V3 Model (September 17, 2026)",
  },
)

# Schemes the model server may use. Upstream insists on https; this fork's mirror is
# plain http on a LAN, and integrity comes from the mandatory sha256 checks instead.
MODEL_SCHEMES = ("http", "https")


def manifest_from_dict(meta: dict):
  """Build a BigModelManifest from one of the dicts above (lazy: no import cycle)."""
  from openpilot.selfdrive.modeld.big_model import BigModelManifest
  return BigModelManifest.from_dict(dict(meta), meta.get("url", ""))


def optional_manifests() -> list:
  """Validated manifests for OPTIONAL_MODELS; a bad entry is skipped, not raised."""
  out = []
  for meta in OPTIONAL_MODELS:
    try:
      out.append(manifest_from_dict(meta))
    except Exception:
      continue
  return out


def _picker_meta() -> tuple[dict[str, str], tuple[str, ...]]:
  """(sha -> short name, leading shas) collected from the pin and the optional models."""
  labels: dict[str, str] = {}
  leading: list[str] = []
  for meta in (PINNED_MODEL, *OPTIONAL_MODELS):
    sha = meta.get("sha256")
    if not isinstance(sha, str):
      continue
    if isinstance(label := meta.get("label"), str) and label:
      labels.setdefault(sha, label)
    if meta.get("picker_first"):
      leading.append(sha)
  return labels, tuple(dict.fromkeys(leading))


def label_for(sha256: str | None, model_id: str | None = None) -> str | None:
  """Short name for the model picker, or None to keep the caller's fallback.

  The on-device index has no label field and the server catalog may be unreachable
  (LAN mirror down, factory-fresh device), so the branch's own models are named here;
  a label from the server catalog still wins (see egpu_model_select.build_models_payload).
  """
  labels, _ = _picker_meta()
  return labels.get(sha256) if isinstance(sha256, str) else None


def picker_rank(sha256: str | None) -> int:
  """Sort key for the model picker: 0 for the models that are listed first."""
  _, leading = _picker_meta()
  return 0 if isinstance(sha256, str) and sha256 in leading else 1


def pinned_manifest(manifest_url: str):
  """The manifest fetch_manifest() should use, or None to keep upstream's logic.

  A pick in the web UI wins over the pin. An explicit manifest_url (CLI/env
  override) is left to upstream, so this only answers for the branch's default.
  """
  from openpilot.selfdrive.modeld.big_model import DEFAULT_MANIFEST_URL
  from openpilot.selfdrive.modeld.model_catalog import selected_manifest

  chosen = selected_manifest()
  if chosen is not None:
    return chosen
  if manifest_url != DEFAULT_MANIFEST_URL:
    return None
  try:
    return manifest_from_dict(PINNED_MODEL)
  except Exception:
    return None
