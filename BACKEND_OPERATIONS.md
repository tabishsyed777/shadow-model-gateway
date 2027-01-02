# Shadow Model Gateway backend operations

Use only approved data and providers. Disable shadow sampling until retention, redaction and consent are reviewed. Keep provider credentials outside client requests. The switch accepts JSON booleans only.

For private operation, set `SHADOWGW_ENV=production` and inject `SHADOWGW_OPERATOR_PASSWORD` from a secret store. Generate a unique random password of at least 32 characters. Use HTTP Basic with username `operator` behind a trusted HTTPS proxy that preserves the host and scheme. Restrict direct access to the upstream and authenticate health probes. Local mode without a password is unauthenticated and must stay on loopback. This is a single-operator control, without per-user roles.

## Release checks

Run the repository test suite on an isolated staging copy. Confirm startup with the intended environment, exercise the changed path and inspect logs for failures. Record the deployed revision and monitor errors, latency and storage usage. Keep the public sample site separate from private data.

## Recovery

Stop new writes, preserve logs and snapshot persistent state. Restore the previous application revision and configuration in staging. Reconcile writes since the snapshot before restoring data or accepting traffic. Verify the original failing case before retrying the release.
