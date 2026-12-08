# The two ingress controllers

This page describes what the roles and playbooks in this repository install for
ingress. It covers the files only. It makes no statement about a running
cluster. Paths are relative to `k3s-lab-bootstrap/` unless noted.

The page gives each setting as its variable and the default that the role's
`defaults/main.yml` holds at the commit that adds this page. A deployment can
set another value. Each task applies under the conditions that its role
states.

The repository installs two Traefik controllers:

- The **main controller** is the Traefik that k3s bundles.
- The **private controller** is a second Traefik release in its own namespace.

## The main controller

The role `base/ingress` configures the Traefik that k3s bundles. Its Service
is `cluster_ingress_service_name` (default `traefik`) in the namespace
`cluster_ingress_service_namespace` (default `kube-system`)
(`roles/base/ingress/defaults/main.yml:7-8`). The playbook
`playbooks/310-ingress-public.yml` runs the role on the first control node
(`playbooks/310-ingress-public.yml:1-6`).

The role patches that Service (`roles/base/ingress/tasks/main.yml:36-50`). The
type is `cluster_ingress_service_type`. Its default is `NodePort` when
`cluster_ingress_mode` is `nodeport-only`, and `LoadBalancer` otherwise
(`roles/base/ingress/defaults/main.yml:11`).

The role accepts five values of `cluster_ingress_mode`
(`roles/base/ingress/tasks/main.yml:2-6`). The default is `metallb-l2`
(`roles/base/ingress/defaults/main.yml:2`).

| Mode | What the role does |
| --- | --- |
| `cloud-native` | Includes the task file named by `cluster_ingress_provider_tasks`, only when that value is not empty. The default is empty. |
| `metallb-l2` | Includes the `metallb` role. The README says L2 mode. |
| `metallb-bgp` | Includes the `metallb` role. The README says BGP mode. |
| `nodeport-only` | Includes no provider task. The default of `cluster_ingress_service_type` is `NodePort`. |
| `single-node-servicelb` | Includes no provider task. The defaults file says it keeps k3s ServiceLB and calls it the sandbox lane default. |

The tasks that include the `metallb` role and the provider task file are at
`roles/base/ingress/tasks/main.yml:8-22`. The default for
`cluster_ingress_provider_tasks` is at
`roles/base/ingress/defaults/main.yml:6`. The first four modes are in the
role's README (`roles/base/ingress/README.md:8-11`). The fifth is in the
defaults file (`roles/base/ingress/defaults/main.yml:9-10`).

The role also writes a `HelmChartConfig` named `traefik` in the namespace
`cluster_ingress_service_namespace`. Its values redirect
the `web` entrypoint to `websecure`
(`roles/base/ingress/tasks/main.yml:66-68`, `:77-87`).

## The private controller

The role `base/ingress-private` installs a second Traefik as a Helm release.
The namespace is `ingress_private_namespace` and the release name is
`ingress_private_release_name`, both with the default `traefik-private`
(`roles/base/ingress-private/defaults/main.yml:2-3`). The ingress class is
`ingress_private_ingressclass`, with the default `traefik-private`
(`roles/base/ingress-private/defaults/main.yml:4`). The Helm task applies its
values when the role's `helm status` command for the release exits with a
nonzero code, or when `ingress_private_force_helm_upgrade` is true (default
`false`). Otherwise the role skips the Helm upgrade
(`roles/base/ingress-private/tasks/main.yml:18-25`, `:82-91`;
`roles/base/ingress-private/defaults/main.yml:24`).

The Helm values set the Service type to `NodePort`. The node port is
`ingress_private_nodeport`, with the default `30443`
(`roles/base/ingress-private/defaults/main.yml:5`;
`roles/base/ingress-private/tasks/main.yml:57-68`). A task asserts that the
Service has the type `NodePort`
(`roles/base/ingress-private/tasks/main.yml:116-127`).

The playbook `playbooks/311-ingress-private.yml` runs the role
(`playbooks/311-ingress-private.yml:9-15`). Its comment says
the instance is for the admin and operator apps, and it lists Grafana, NetBox,
AWX, Forgejo HTTPS and the registry. The comment also says the node port is
reachable from the node's Tailscale address
(`playbooks/311-ingress-private.yml:2-7`).

The Helm values set `ingressClass` for the Ingress provider to
`ingress_private_ingressclass`. It sets no class for the
CRD provider (`roles/base/ingress-private/tasks/main.yml:47-56`).

## The class each app sets

Each app's role default names an ingress class. Six defaults name
`traefik-private`:

| App | Default | Where the role uses it |
| --- | --- | --- |
| Grafana | `grafana_ingress_class` (`roles/base/grafana/defaults/main.yml:26`) | The annotation `traefik.ingress.kubernetes.io/router.ingressclass` on its `IngressRoute` (`roles/base/grafana/tasks/main.yml:203`) |
| NetBox | `netbox_ingress_class` (`roles/stack/operator/netbox/defaults/main.yml:71`) | The same annotation (`roles/stack/operator/netbox/tasks/main.yml:510`) |
| AWX | `awx_ingress_class` (`roles/stack/operator/awx/defaults/main.yml:62`) | The same annotation (`roles/stack/operator/awx/tasks/main.yml:300`) |
| LibreNMS | `librenms_ingress_class` (`roles/modules/infra-monitoring/librenms/defaults/main.yml:5`) | The same annotation (`roles/modules/infra-monitoring/librenms/tasks/main.yml:235`) |
| Forgejo | `forgejo_ingress_class_name` (`roles/stack/operator/forgejo/defaults/main.yml:32`) | `className` in the chart values (`roles/stack/operator/forgejo/templates/values.yml.j2:16`) |
| Console | `cms_ingress_class` (`roles/stack/operator/cms/defaults/main.yml:14`) | `className` in the chart values (`roles/stack/operator/cms/templates/values.yml.j2:16`) |

The approval page's route is an `IngressRouteTCP`. The template names no class
for it (`roles/stack/operator/approval-service/templates/exposure.yml.j2:22-39`).

This page covers only the apps in the table and the approval page. It doesn't
say that every app is covered.

## How the private controller is reached

The role `base/tailscale` joins a node to the VPN with `tailscale up`
(`roles/base/tailscale/tasks/main.yml:176-184`). It also installs a systemd
unit named `traefik-private-forwarder`
(`roles/base/tailscale/tasks/main.yml:243-269`). The unit's `ExecStart` runs
`socat`. It listens on port 443 at the node's VPN address (`tailscale_ip`,
which the role reads from the node) and forwards to the port
`tailscale_private_nodeport` at the loopback address
(`roles/base/tailscale/tasks/main.yml:193-201`, `:257`).

The forwarder's port comes from `tailscale_private_nodeport`, which defaults to
`30443`. The defaults file says the value "Must match
`ingress_private_nodeport`" (`roles/base/tailscale/defaults/main.yml:25-27`).

The playbook `playbooks/321-tailscale.yml` runs the role on every node in the
`k3s` group. Its comment says that each node publishes its own forwarder
(`playbooks/321-tailscale.yml:2-7`, `:20-25`).

The role's closing message names the app addresses as
`https://<app>.<cluster-domain>`, with no port
(`roles/base/tailscale/tasks/main.yml:271-273`). The message fills the cluster
domain from `cert_manager_cluster_domain`. For example, with the cluster
domain `dmf.example.com`, the pattern gives `https://<app>.dmf.example.com`.
This page writes a node's VPN address as `<vpn-address>` and its other address
as `<node-address>`.

## What the sandbox profile changes

The sandbox pre-seed wrapper imports `310-ingress-public.yml`
(`bootstrap-sandbox-provision-pre-seed.yml:33-34`). Its list of imports has
neither `311-ingress-private.yml` nor `321-tailscale.yml`
(`bootstrap-sandbox-provision-pre-seed.yml:13-54`). Its comment says the
wrapper omits private ingress and Headscale/Tailscale
(`bootstrap-sandbox-provision-pre-seed.yml:4-7`). The repository README says
the same (`README.md:199-201`, in the repository root).

The profile prelude `bootstrap-sandbox-profile.yml` sets these defaults. Each
one applies only when the value isn't set already:

- `dmf_ingress_mode` is `single-node-servicelb`
  (`bootstrap-sandbox-profile.yml:17`).
- `cluster_ingress_mode` takes `dmf_ingress_mode`, and `single-node-servicelb`
  when neither is set (`bootstrap-sandbox-profile.yml:25`).
- `dmf_tailscale_enabled` is `false` (`bootstrap-sandbox-profile.yml:21`).
- The class is `traefik` for five apps: Forgejo (`forgejo_ingress_class_name`),
  NetBox (`netbox_ingress_class`), AWX (`awx_ingress_class`), the console
  (`cms_ingress_class`) and Grafana (`grafana_ingress_class`)
  (`bootstrap-sandbox-profile.yml:32-40`).

The prelude sets no class for LibreNMS. The default of `librenms_ingress_class`
is `traefik-private` (`roles/modules/infra-monitoring/librenms/defaults/main.yml:5`).

When `cluster_ingress_mode` is `single-node-servicelb`, the role adds the
`ingress_upload_timeout_args` list to the `additionalArguments` of the
`HelmChartConfig` for the main controller. The list sets `readTimeout`,
`writeTimeout` and `idleTimeout` on the `websecure` entrypoint
(`roles/base/ingress/defaults/main.yml:23-26`;
`roles/base/ingress/tasks/main.yml:70-72`). The comments give the reason. They
say that in this mode the bundled Traefik also carries the admin and registry
uploads, and that other modes route those uploads through `traefik-private`
(`roles/base/ingress/defaults/main.yml:16-22`;
`roles/base/ingress/tasks/main.yml:58-61`).

## Known gaps

The repository holds no rule for the items below. Three point to the issue
[dmfdeploy/dmfdeploy#1075](https://github.com/dmfdeploy/dmfdeploy/issues/1075).
Two point to [dmfdeploy/dmfdeploy#864](https://github.com/dmfdeploy/dmfdeploy/issues/864).

1. The repository holds no rule for restricting the private node port to the
   VPN. The host firewall template sets the input chain policy to `drop`. It
   renders accept rules for the private cluster network
   (`harden_private_cidr`), the public TCP ports (`harden_public_tcp_ports`,
   default `[80, 443]`) and the interface `tailscale0`. No line in the template names the node port
   (`roles/base/harden/templates/nftables.conf.j2:9-58`;
   `roles/base/harden/defaults/main.yml:13-16`). The Helm values set no address
   for the node port (`roles/base/ingress-private/tasks/main.yml:46-68`).
   Tracked in dmfdeploy/dmfdeploy#1075.
2. The repository holds no rule for a class on the private controller's CRD
   provider. The role sets a class only for the Ingress provider
   (`roles/base/ingress-private/tasks/main.yml:47-56`). The `HelmChartConfig` for
   the main controller sets no class for either provider
   (`roles/base/ingress/tasks/main.yml:62-87`). Tracked in
   dmfdeploy/dmfdeploy#1075.
3. The repository holds no rule for the split between the two controllers in a
   decision record. The repository shows no reason for the split beyond the
   comment in the playbook `311-ingress-private.yml`
   (`playbooks/311-ingress-private.yml:2-7`, repeated in
   `roles/base/ingress-private/tasks/main.yml:2-6`) and the lines on the
   private lane in [the platform plan in the umbrella repo](https://github.com/dmfdeploy/dmfdeploy/blob/main/docs/architecture/dmfdeploy-platform-plan.md)
   (`docs/architecture/dmfdeploy-platform-plan.md:30-32` in that repository).
   Other comments name the private lane for an app or a path, such as
   `roles/stack/operator/forgejo/defaults/main.yml:29-31` and
   `roles/base/ingress-private/defaults/main.yml:26-30`, and give no other
   reason for the split. Tracked in dmfdeploy/dmfdeploy#1075.
4. The repository holds no rule for matching the LAN announcement's address
   to the address where the main controller listens. The default of
   `lan_mdns_node_address` is `k3s_node_ip`, or `ansible_host` when
   `k3s_node_ip` isn't set. Its comment says the playbook sets it to the node's
   internal address (`roles/base/lan-mdns/defaults/main.yml:7-9`). The role
   stops in the LAN lane when the ingress mode is `nodeport-only`. It reads the
   mode as `cluster_ingress_mode`, else `dmf_ingress_mode`, else `metallb-l2`
   (`roles/base/lan-mdns/defaults/main.yml:10-13`,
   `roles/base/lan-mdns/tasks/main.yml:9-17`). In the other modes the
   announcement keeps the node's address. Tracked in dmfdeploy/dmfdeploy#864.
5. The approval page's route names one `MiddlewareTCP` that sets
   `inFlightConn` from `approval_service_page_connection_limit`
   (`roles/stack/operator/approval-service/templates/exposure.yml.j2:22-48`).
   The variable defaults to 20, and the role still stops while it is empty or
   not an integer of at least 1 (`roles/stack/operator/approval-service/tasks/main.yml:69-76`).
   The live check can change the number (cases 61 and 65 of the plan). The repository holds no rule for which client
   address the limit counts. Tracked in dmfdeploy/dmfdeploy#864.
