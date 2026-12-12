"""在隔离专库逐项核对来源权限、精确资格、凭据及 OAuth 恢复。"""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from frozen_control import FrozenControl, load_key_environment  # noqa: E402
from src.data.minute_postgres import connect  # noqa: E402
from src.services.provider_credentials import CredentialPatch, decode_credential_plaintext, encode_credential_plaintext  # noqa: E402
from src.data.provider_postgres import ProviderPostgresStore, PostgresOAuthStore  # noqa: E402
from src.services.thesis_ledger_account_access_store import configured_level, load_record  # noqa: E402
from src.services.thesis_ledger_capability_sources import CAPABILITY_SOURCES  # noqa: E402
from src.services.thesis_ledger_capability_verification import VerificationCatalog  # noqa: E402
from src.services.thesis_ledger_control import ControlContractError, _decrypt_secret, _encrypt_secret, credential_snapshot_from_row  # noqa: E402


def verify_snapshot(path):
    source, target = FrozenControl(path), ProviderPostgresStore()
    with source._connect() as db:
        configs = db.execute("SELECT provider_id, credential_ciphertext IS NOT NULL FROM thesis_ledger_provider_config").fetchall()
        providers = db.execute("SELECT provider_id FROM thesis_ledger_account_access WHERE provider_id!='@identity-key'").fetchall()
    unknown = []
    for provider, encrypted in configs:
        try:
            before = source.provider_credential_snapshot(provider)
        except ControlContractError as error:
            if error.code != "UNKNOWN_PROVIDER":
                raise
            try:
                target.provider_credential_snapshot(provider)
            except ControlContractError as migrated_error:
                assert migrated_error.code == error.code
            else:
                raise AssertionError("历史来源被意外启用")
            unknown.append(provider)
        else:
            after = target.provider_credential_snapshot(provider)
            assert before == after
            if encrypted:
                assert after.values and after.source == "control"
        if encrypted:
            with connect() as db:
                saved = db.execute("SELECT secret_key_version, credential_ciphertext FROM thesis_ledger_provider_config "
                                   "WHERE provider_id=%s", (provider,)).fetchone()
            credential = decode_credential_plaintext(_decrypt_secret(saved["secret_key_version"], saved["credential_ciphertext"]))
            assert credential.values
    reports = {}
    for provider, in providers:
        definition = CAPABILITY_SOURCES.source(provider)
        snapshot = source.provider_credential_snapshot(provider)
        if definition.account_access_snapshot:
            snapshot = definition.account_access_snapshot(snapshot)
        old = load_record(source, snapshot, configured_level(source, provider))
        new = target.account_report(provider)
        assert old and old == new, f"{provider} 的现用账号报告不匹配"
        reports[provider] = len(new["routes"])
    previous, migrated = VerificationCatalog(source), target.verification_catalog()
    assert previous.records == migrated.records and previous.private_key == migrated.private_key
    states = Counter()
    for route in previous.records:
        key, target_spec = json.loads(route)
        a, b = previous.read(key, target_spec), migrated.read(key, target_spec)
        assert a == b
        states[b["state"]] += 1
    print("来源配置", len(configs), "密文解密", sum(r[1] for r in configs), "未登记的历史来源", sorted(unknown),
          "现用权限项", reports, "历史资格按当前配置复读", dict(states), flush=True)


def controlled_changes():
    store = ProviderPostgresStore()
    oauth = PostgresOAuthStore(encrypt=_encrypt_secret)
    session, created = oauth.create("p2a-fixture")
    assert created
    assert oauth.set_authorization_url(session["sessionId"], "https://openapi.longbridge.com/oauth2/authorize?state=p2a")
    token = json.dumps({"client_id":"p2a-fixture","access_token":"fixture-access","refresh_token":"fixture-refresh","expires_at":2000000000})
    oauth.save_authorized_token(session["sessionId"], token)
    assert oauth.get(session["sessionId"])["status"] == "succeeded"
    assert store.provider_credential_snapshot("longbridge").values["tokenJson"] == token
    unfinished, created = oauth.create("p2a-fixture")
    assert created
    subprocess.run([sys.executable, "-B", __file__, "recover", unfinished["sessionId"]], check=True)
    # 在隔离副本修改一项真实报告绑定的配置，只使用受控的新密文。
    provider = "tickflow"
    prior = store.account_report(provider)
    assert prior
    original = store.provider_credential_snapshot(provider)
    report = {**prior, "routes": [prior["routes"][0]]}

    def change_key(db, value):
        version, encrypted = _encrypt_secret(encode_credential_plaintext(
            CredentialPatch("api_key", {"apiKey": value})))
        row = db.execute("UPDATE thesis_ledger_provider_config SET credential_ciphertext=%s,secret_key_version=%s,"
                         "credential_version=credential_version+1,config_version=config_version+1 "
                         "WHERE provider_id=%s RETURNING *", (encrypted, version, provider)).fetchone()
        return credential_snapshot_from_row(provider, row)

    try:
        with connect() as db:
            change_key(db, "p2a-fixture-key")
            store.write_account_report(db, original, None, report)
    except ControlContractError as error:
        assert error.code == "PROVIDER_CREDENTIAL_CHANGED"
    else:
        raise AssertionError("旧凭据上下文的权限报告被接受")
    assert store.provider_credential_snapshot(provider) == original and store.account_report(provider) == prior
    with connect() as db:
        changed = change_key(db, "p2a-fixture-key")
        saved = store.write_account_report(db, changed, None, report)
    assert store.provider_credential_snapshot(provider) == changed and store.account_report(provider) == saved
    with connect() as db:
        change_key(db, "p2a-second-fixture-key")
    assert store.account_report(provider) is None
    print("受控授权成功、独立进程结束未完成会话、凭据与报告同事务提交和回滚、换凭据后旧权限失效",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["read","recover"])
    parser.add_argument("value")
    parser.add_argument("--key-env", type=Path)
    args = parser.parse_args()
    with connect() as db:
        assert os.environ.get("DSA_ISOLATED_MAIN_DB") and db.info.dbname == "dsa_fixture" and db.info.user == "dsa_fixture_app"
    if args.key_env:
        load_key_environment(args.key_env)
    if args.mode == "read":
        migration = str(Path(__file__).with_name("migrate-provider-postgres.py"))
        for flags in (["--verify-only"], []):
            subprocess.run([sys.executable, "-B", migration, args.value, *flags], check=True)
        verify_snapshot(Path(args.value))
        controlled_changes()
    else:
        oauth = PostgresOAuthStore(encrypt=_encrypt_secret)
        assert oauth.recover_pending() == 1
        assert oauth.get(args.value)["errorCode"] == "OAUTH_RESTARTED"
