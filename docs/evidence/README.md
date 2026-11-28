# Evidence

Records of proof runs that a page in this repository relies on. Each file is one run, named
`<subject>-proof-<YYYY-MM-DD>-<region>.md`, and holds only measured values: what was run, the
commit and infrastructure revision, the printed lines the claim rests on, and what was left
afterwards. A page quotes the newest record for its subject; a claim with no record here is
not validated.

## Own-account proof

`own-account-proof-<date>-<region>.md` records one full run of
[Run Pellier in your own account](../run-in-your-own-account.md): the `deploy` command's
`Stack ready in` line, the readiness check and the four labs' pass lines run on the host, the
`teardown` command's `Stack deleted in` line and its **Left in place** list, and the
`describe-stacks`, `list-functions` and `list-buckets` results after it.

## Cost proof

`cost-proof-<date>-<region>.md` records the usage behind the cost section of
[Run Pellier in your own account](../run-in-your-own-account.md#1-what-you-get-and-what-it-costs):
the CloudWatch metrics of one scripted pass through the labs, Aurora's capacity over the day,
the template's billed resources, and the list prices read that day.

## Readiness browser path proof

`readiness-browser-path-proof-<date>-<region>.md` records the event readiness check run
from a laptop against one provisioned event account: the requests it makes as a participant's
browser would and what each answered (the Storefront page, Pellier's health and the Code
Editor server's health), and the `--accounts` and `--recheck` rows, as
described in [Every account of an event, before participants arrive](../AGENTCORE-READINESS.md#every-account-of-an-event-before-participants-arrive-event-operators).
