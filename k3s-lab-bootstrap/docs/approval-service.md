# The approval service

The approval service is the page that enrolls and approves with a passkey,
together with the audit owner that writes its record. The role
`approval-service` deploys the service in the namespace `dmf-approval`. It
deploys the audit owner in the OpenBao namespace by default
(`approval_service_owner_namespace`,
`roles/stack/operator/approval-service/defaults/main.yml:9`; comment at 6-7).
The role renders both at zero replicas (`approval_service_replicas`, `defaults/main.yml:17`)
until a later change adds the playbook that switches the service on.
Paths in dmf-init are relative to `src/dmf_init/` at release v0.5.1 (300ed80).

## When a step fails

The service writes one JSON line for some refused steps to `attempts.jsonl` in
its counter directory, which the role mounts at `/counter`
(`approval_service_counter_mount_path`, `defaults/main.yml:96`). A line has
three fields: `time` (epoch seconds), `source` (the peer address) and `reason`
(`audit/counter.py:53`). The file keeps the last 1000 lines
(`audit/counter.py:11`). The service compacts it when it passes 2000 lines
(`audit/counter.py:58`) and writes the count of dropped lines to `counter.json`
(`audit/counter.py:66-69`).

Not every refusal is written. When nothing is live or retained, the service
refuses without a record (`approval/public_http.py:225-226`). A call during a
pause is not counted (`approval/limits.py:63-68`).

To read the last 50 lines, run this command. It comes from the code and was not
run against a cluster.

```sh
kubectl -n dmf-approval exec deploy/approval-service -- tail -n 50 /counter/attempts.jsonl
```

`source` is the address of the peer. It is the ingress controller's address
unless the live check shows that the controller passes the client's address.

### Reason words

Each word has the file and line in `approval/` that raises it. A word can come from more lines.

| Family | Words | What they mean |
| --- | --- | --- |
| Before a session is named | `method` (public_http.py:237), `oversize` (public_http.py:237), `unknown-session` (public_http.py:242) | The request is not a POST, its body is too large or has no usable length, or it names no live session. |
| An unexpected failure | `error` (public_http.py:249) | The call raised an exception that no flow names. |
| The shape of the request | `encoding` (approve_flow.py:78), `response` (approve_flow.py:113), `request` (enrollment.py:85), `step` (enroll_core.py:78), `kind` (enroll_core.py:86), `unknown` (approve_flow.py:223) | A field is not unpadded base64url, the response or request lacks a key or holds an extra one, the step is not known or does not fit the enrollment, or the session has no flow. |
| The state of the session | `state` (approve_flow.py:174), `registry` (approve_flow.py:177), `message` (approve_flow.py:189), `purpose` (webauthn_purpose.py:41) | The session is in another state than the step needs, the registry is empty or has changed, the session message is invalid, or the session has another purpose. |
| Copies and commits | `no-copy` (approve_flow.py:215), `copy` (enrollment.py:118), `refused` (enroll_commit.py:89) | A registered credential has no stored copy, the copy text is not valid, or the commit of the change was refused. |
| What the person enters | `secret` (enrollment.py:78), `code` (enroll_flow.py:420), `fingerprint` (enroll_flow.py:216), `label` (enrollment.py:96), `group` (enrollment.py:139), `key` (enroll_flow.py:282) | The release secret, the enrollment code or the fingerprint is wrong. The label breaks the label rule or is in use (`enroll_flow.py:264`). The group is not `new` or a known group. The bound key has the wrong length. |
| The credential | `credential` (enroll_flow.py:159), `credential-id` (webauthn_data.py:68) | The credential is not the pending one, or its ID has a bad length. |
| The passkey's data | `truncated` (webauthn_cbor.py:38), `trailing-bytes` (webauthn_cbor.py:48), `cbor` (webauthn_cbor.py:57), `attestation` (webauthn_cbor.py:91), `cose-key` (webauthn_cbor.py:121), `auth-data` (webauthn_data.py:36), `flags` (webauthn_data.py:39) | The data ends early, has bytes after its last field, is not valid CBOR, is not an attestation of format `none`, holds a key that is not an allowed P-256 key, or has authenticator data that is too short or sets a flag that does not fit. |
| The session message | `expired` (webauthn_verify.py:63), `epoch` (webauthn_verify.py:64), `nonce` (webauthn_verify.py:65), `rp-id` (webauthn_verify.py:66) | The session has expired or comes from an earlier start of the service, the nonce was used before, or the message names another RP ID. |
| The client data | `client-data` (webauthn_verify.py:90), `type` (webauthn_verify.py:96), `challenge` (webauthn_verify.py:98), `origin` (webauthn_verify.py:100), `cross-origin` (webauthn_verify.py:101), `top-origin` (webauthn_verify.py:102) | The client data is not one valid JSON object, or its ceremony type, challenge or origin is wrong, or its `crossOrigin` is set to anything but false, or it runs in a frame of another site. |
| The authenticator | `rp-id-hash` (webauthn_verify.py:111), `user-present` (webauthn_verify.py:117), `user-verified` (webauthn_verify.py:119) | The RP ID hash is not the page's, or the authenticator did not report presence or verify the user. |
| The signature | `signature` (webauthn_verify.py:128), `counter` (webauthn_verify.py:134) | The signature does not verify, or its counter did not rise. |

## The connection limit

The ingress allows 20 connections in flight from each client address by
default (`approval_service_page_connection_limit`, `defaults/main.yml:42`). The
live check can change the number. The ingress refuses a new connection over
the limit. The service sets no limit. The role stops while the variable is empty or not
an integer of at least 1 (`roles/stack/operator/approval-service/tasks/main.yml:69-76`).

## A new certificate

The service reads its certificate files once, at start
(`approval/public_http.py:83-90`). Each time cert-manager writes a new
certificate to the Secret `dmf-approval-page-tls`, the service needs a
restart. Nothing restarts it on its own today. A later change, row D12c of the
approval service's build plan in dmfdeploy/dmfdeploy, lets the service take up
a renewed certificate without a playbook run. By
default, renewal starts 30 days before the certificate ends
(`cert_manager_local_ca_renew_before`,
`roles/base/cert-manager/defaults/main.yml:114`). Restart the service after the
new certificate is in the Secret and before the old one ends. Use one of these:

- Run `kubectl -n dmf-approval rollout restart deploy/approval-service`.
- Once the playbook that switches the service on exists, run it again after
  the new certificate is in the Secret. The pod template carries the annotation
  `checksum/page-tls`, a hash of the certificate
  (`roles/stack/operator/approval-service/templates/deployment-service.yml.j2:25`),
  so a changed certificate restarts the pod.

A restart ends open sessions and leaves a short gap, because the Deployment
uses `strategy: Recreate` (`deployment-service.yml.j2:15-16`). To read the
dates of the certificate, run this command. It comes from the chart and was not
run against a cluster.

```sh
kubectl -n dmf-approval get certificate dmf-approval-page \
  -o jsonpath='{.status.notAfter}{" "}{.status.renewalTime}{"\n"}'
```
