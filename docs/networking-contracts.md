# Networking contract verification

Networking is partially implemented. A method being present in the SDK does
not mean its full lifecycle has passed a live test. New networking mutations
must have verified MTN request/response shapes and a guarded live test before
being described as supported.

## Verification recorded on 2026-11-05

Credentials were loaded through `ClientSettings`; no credential values were
printed. Authenticated reads of `/api/whoami`, `/api/networks`,
`/api/networks/routers`, and `/api/network-router-types` timed out. Additional
requests to the console root and `/api/whoami` returned HTTP 403 with an HTML
content type. These results do not establish whether the token is valid or
whether the response originates from the application or an intermediary.

No resources were created, changed, or deleted during this verification.
No response fixtures were recorded because no usable JSON contract was
received. These probes were blocked at the time. Later that day the authenticated suite
passed 17 checks and skipped 16 across domains. The networking checks exercised
network/router collections and details, subnet parents and embedded interfaces.

The operator also observed HTTP 504 from the browser's `/ping` request while
the HPE Morpheus loading page was displayed. Offline implementation and mocked
testing continued during that incident.

## Router reliability implemented offline

- A successful creation response's router ID is preserved in
  `error.response["router_id"]` if the following read or waiter fails.
- HTTP exception classes and operation metadata are preserved.
- Waiter options are validated before a creation request is submitted.
- Deletion treats HTTP 404 as already absent, including deletion races;
  other failures propagate. A JSON `success: false` is reported as failure.
- Waiter timeouts and failed states carry the router ID for recovery.
- The example records the ID before waiting and uses it for optional cleanup.

These behaviors have mocked regression coverage. The guarded run later on
2026-11-05 created a router on a throwaway network, waited for readiness,
then deleted both resources. Error and timeout behavior still relies on
mocked coverage. See the [live test instructions](live-contract-tests.md).

## Operation inventory

| Area | Current SDK operations | Next verification needed |
| --- | --- | --- |
| Networks | List/get, name lookup, create/update/delete | Update and backend readiness after changes |
| Subnets | List and parent-scoped lookup | Missing parent references and standalone mutation contract |
| Routers | List/get, create/delete, readiness/deletion waiters | External gateway reconciliation after a change |
| Router interfaces | Embedded discovery and subnet lookup | Attach/detach endpoint, payload and convergence |
| Routes | No dedicated service | Endpoint, models and mutation behavior |
| IP pools | Pool and address discovery | Pagination, ownership and allocation semantics |
| Floating IPs | Request external-network assignment during instance provisioning | Standalone discovery, allocation, association and release contracts |
| Security groups | Group and rule CRUD | Dedicated live lifecycle and rule enforcement verification |
| Load balancers/VPN | No dedicated modern service | Tenant availability and provider-specific API contracts |

IP-pool address lookup is not proof of floating-IP support. Likewise,
`networkSubnet` in the router creation payload does not prove that the same
field is returned in a router response.

## Repeatable read-only verification

The SDK supports network creation preflight.
`networks.validate_create(request)` validates CIDR/gateway/DNS inputs before
discovery, then checks group/zone association, zone availability, creatable
OpenStack network type and scoped pool membership. `create(validate=True)`
performs the same checks before POST. This is opt-in for compatibility and
does not reserve resources or check provider-side address conflicts. It has
mocked regression tests and passed guarded network creation on 2026-11-05.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_networking.py -q -x -m "not mutation" --tb=short
```

The suite first checks authenticated connectivity, then checks collection
envelopes, detail retrieval, subnet parent references, and embedded router
interfaces. Authentication, permission and connection failures fail the run.
An empty collection skips the associated detail check; that skip must not be
reported as a verified contract. Tests marked `mutation` create and delete
resources and run only with `MTN_CLOUD_ALLOW_MUTATIONS=1`; all others perform
GET requests only.

Observed on 2026-11-05: immediately after a network is created,
`GET /networks/{id}/subnets` can return a subnet belonging to a different
network for about 10 seconds. `list_subnets` drops subnets whose parent
reference names another network, so callers see an empty list until the new
subnet exists.

The [roadmap](roadmap.md) records the guarded network, router and instance
lifecycles and their remaining verification gaps.

## Diagnose an instance from the CLI

Run `mtncloud networks doctor INSTANCE` with a positive instance ID or its
unique exact name. Add current numeric IDs for the router and security group
you want to inspect. This example uses illustrative IDs.

```bash
mtncloud networks doctor 101 --router-id 202 --security-group-id 303 \
  --candidate-external-network-id 404 -o json
```

The command uses the instance detail, one subnet GET per distinct reported
interface network, and detail GETs for the selected router and group. When the instance reports network IDs and no
router was selected, the command lists routers, scoped to the reported group
and zone when available. Name
resolution uses the paginated instance list first. The comparison takes
an **external network ID** whose membership you have independently established
for the candidate floating IP. The router detail supplies the other side of
the comparison. A network IP pool ID, address prefix, or portal action label
cannot establish membership.

| Field in `mtncloud.network-doctor/v1` | How to interpret it |
| --- | --- |
| `instance_group_id`, `instance_zone_id`, `interface_network_ids` | IDs from instance detail. A null entry is an unresolved reference. |
| `networks` | Subnets returned for each reported network, separated by whether the response confirms the parent. A subnet on the network is a candidate for the VM. |
| `router_ids_reporting_shared_network` | Candidate router IDs whose list entries explicitly reference an instance network. Null means discovery was skipped. Sparse list entries can hide candidates. |
| `router_interface_network_ids`, `shared_network_ids` | Reported router interface references and their observed intersection with the instance's networks. An empty intersection can result from incomplete metadata. |
| `gateway_comparison` | `match`, `mismatch`, or `unknown` for the candidate and the **selected** router. Confirm this is the workload's router. |
| `reported_ingress` | `present` means a rule declares ingress, including disabled or deny rules. `absent` requires an explicit rules list with no ingress and no unknown directions. Missing evidence gives `unknown`. |
| `external_ip_reported` | True when the SDK has a nonempty external IP field. Otherwise null. |
| `effective_ingress`, `floating_ip_association`, `reachability` | Group attachment, rule enforcement and NAT binding need independent evidence. Packet reachability requires a separate probe. |

The report contains IDs and warnings and omits addresses, rule sources,
resource names and provider configuration. Reads are sequential observations.
Warnings exit 0. A failed read leaves stdout empty and uses the usual CLI error
codes, including 4 for missing resources, 5 for an ambiguous name and 6 for
denied access. Explicit debug mode can expose original exceptions.

### Security-group ownership and floating-IP evidence

In November 2026 MTN support told the lab operator that its team managed
security groups and their rules for this environment. The operator reported
ingress rules disappearing after creation. The cause, permissions for other
tenants and current effective rules are unknown. For this tenant give support
the intended source CIDR, protocol and port range. Confirm attachment and
re-read the rules after the agreed interval before testing reachability.

Support also confirmed that the candidate IP must belong to the router's external
network. MTN documents selecting a floating IP in the portal. A standalone
allocation, association, disassociation or release API contract (including tenant
permissions and completion evidence) is still missing from the reviewed sources.
[MTN public access guide](https://cloud.mtn.ng/documentation/guide/get-started)

To verify the CLI against existing test resources, set `MTN_CLOUD_TEST_INSTANCE_ID`
and optionally `MTN_CLOUD_TEST_ROUTER_ID`, `MTN_CLOUD_TEST_SECURITY_GROUP_ID`
and `MTN_CLOUD_TEST_CANDIDATE_EXTERNAL_NETWORK_ID` (with router ID). Run the
guarded `test_live_network_doctor` in this suite with live reads enabled.
