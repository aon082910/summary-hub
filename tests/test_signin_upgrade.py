"""A second step, backup codes and SSO link stored by the released 2.0.1 code (signin2.py) still work after the
update to AoN Sign-In 2.1.0 (aon_signin/one_account.py, seal.py, sso.py).

tests/fixtures/signin_2_0_1_state.json was made by running the released signin2.py once: the 32-byte key file
(test values, not a real key), the stored security text, the authenticator secret and the backup codes. The
stored text and the key file are not changed by 2.1.0 (README, "Upgrading apps from 2.0.2")."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import oidc_fake
from summary_hub import web
from summary_hub.aon_signin import totp_code
from summary_hub.aon_signin.one_account import DONE, STEP, SecondStepError, Security
from summary_hub.aon_signin.seal import Sealer
from summary_hub.aon_signin.sso import SSOSettings
from test_p2 import settings
from test_p5 import PW, claim
from test_signin2_core import CLIENT, MemStore, flow, sso_round
from test_signin2_web import callback, code_step, login, sign_out

OLD = json.loads((Path(__file__).parent / "fixtures" / "signin_2_0_1_state.json").read_text(encoding="utf-8"))


@pytest.fixture
def stored(tmp_path):
    """The key file and the security text the released version left behind."""
    key = tmp_path / "signin.key"
    key.write_bytes(bytes.fromhex(OLD["key_hex"]))
    store = MemStore()
    store.text = OLD["security_text"]
    return Security(store, Sealer(key), OLD["account"], "Summary-Hub")


def test_old_state_still_opens(stored):
    assert stored.is_on() and stored.backup_left() == 10 and stored.oidc_key() == OLD["oidc_key"]
    assert stored.check("000000") is None
    assert stored.check(totp_code(OLD["totp_secret"])) == "code"
    assert stored.check(OLD["backup_codes"][3]) == "backup code" and stored.backup_left() == 9
    assert stored.check(OLD["backup_codes"][3]) is None                    # used up
    assert json.loads(stored.store.text)["oidc_key"] == OLD["oidc_key"]    # the link survives a code check


def test_old_state_new_flow(stored):
    """Second step then SSO sign-in through the bound key, with the 2.1.0 limiter flow."""
    two = flow(stored)
    out = two.begin_step(CLIENT)
    assert out.result == STEP
    assert two.finish_step(CLIENT, out.token, totp_code(OLD["totp_secret"])).result == DONE
    query, binding = sso_round(two)
    out = two.sso_finish(CLIENT, query, binding, None, False)           # OIDC_PROVIDER_2FA off: the app's step follows
    assert out.result == STEP and out.via == "sso"
    assert two.finish_step(CLIENT, out.token, OLD["backup_codes"][0]).result == DONE


def test_old_state_turn_off_and_reset(stored):
    with pytest.raises(SecondStepError, match="Remove the single sign-on link first"):
        stored.turn_off()
    assert stored.is_on() and stored.oidc_key() == OLD["oidc_key"]
    stored.reset()
    assert stored.store.text is None and not stored.is_on() and stored.oidc_key() == ""


def test_old_secret_does_not_open_with_another_key(stored, tmp_path):
    other = tmp_path / "other.key"
    other.write_bytes(bytes(32))
    stored.sealer = Sealer(other)
    assert stored.check(totp_code(OLD["totp_secret"])) is None


# ---- through Summary-Hub's own pages and auth.json -----------------------------------------------------------

def test_old_state_through_the_pages(tmp_path):
    s = settings(tmp_path)
    s.sso = SSOSettings.from_env(oidc_fake.sso_env())
    s.key_file.parent.mkdir(parents=True, exist_ok=True)
    s.key_file.write_bytes(bytes.fromhex(OLD["key_hex"]))                          # the key the old release made
    provider = oidc_fake.FakeProvider()
    app = web.create_app(s, start_worker=False, sso_http=provider)
    c = claim(app)
    auth = app.state.auth
    assert s.key_file.read_bytes() == bytes.fromhex(OLD["key_hex"])                # kept, not replaced
    assert auth.security.store.swap(None, OLD["security_text"])                    # what the old release wrote
    assert json.loads(auth.path.read_text())["security"] == OLD["security_text"]
    sign_out(c)
    r = login(c)
    assert r.headers["location"] == "/login/code" and web.COOKIE not in r.cookies
    assert code_step(c, totp_code(OLD["totp_secret"])).headers["location"] == "/"
    sign_out(c)
    login(c)
    assert code_step(c, OLD["backup_codes"][1]).status_code == 303                 # a backup code
    assert auth.security.backup_left() == 9
    # SSO through the key bound by the old release
    sign_out(c)
    q = oidc_fake.begin(c, provider)
    r = callback(c, q)
    assert r.headers["location"] == "/login/code" and web.COOKIE not in r.cookies
    assert code_step(c, OLD["backup_codes"][2]).status_code == 303
    # turning the second step off while linked: the message, not a 500
    r = c.post("/settings/security/off", data={"password": PW, "code": OLD["backup_codes"][4]})
    assert r.status_code == 400 and "Remove the single sign-on link first" in r.text
    assert auth.security.is_on() and auth.security.oidc_key() == OLD["oidc_key"]
