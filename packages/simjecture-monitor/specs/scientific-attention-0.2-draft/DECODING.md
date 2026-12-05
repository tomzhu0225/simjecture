# Constrained masked-decision decoding profile

`scientific-route-question/v1` is an optional decoding and training profile for
the scientific attention 0.2 contract. It keeps the same observation, five
masked fields, and single model forward pass, and conditions the joint
distribution over route and question pairs on structural validity.

## Public constraint and normalized distribution

The model scores route, question reference, basis, and two evidence references.
An ordinary route uses question `none`; a knowledge or literature route uses a
question alias present in that observation. All visible questions remain
structurally selectable, including resolved questions, while the host admission
gate checks usefulness, freshness, persistence, and active or recent work. No
scientific measurement, fault label, or outcome enters the constraint.

For raw candidate probabilities `p_r` and `p_q`, the profile computes:

```text
P(r, q | observation) = p_r(r) p_q(q) I(valid(r,q)) / Z
Z = sum over valid (r,q) of p_r(r) p_q(q)
```

The other three fields retain their independent normalized distributions. The
implementation normalizes saved marginal probabilities before reporting
validity mass. Sampling draws the route/question pair jointly, and greedy
decoding selects the joint maximum without repairing sampled answers or
inventing citations. Zero probability mass on valid combinations is reported as
an error.

At most 16 visible questions produce 85 valid route/question pairs — small
host-side arithmetic with no added model tokens or forward passes. The
scientific field schema must match the compiler; general decision inputs use
the `independent/v1` profile.

## Serving, collection, and training bindings

Enable the profile in the attention server and workflow plan:

```text
--decision-distribution scientific-route-question/v1
```

Both single-adapter and named-adapter servers accept this flag. The collection
plan binds it ahead of execution, checks server health, and forwards it to
every sampled request; the workflow runner forwards it for greedy evaluations,
and mismatches are rejected.

The service retains raw model probabilities and independent greedy answers
alongside the decoded answer. Each sampled behavior receipt records the
distribution version, seed, sampled joint log probability, support hash, and
log validity mass together with prompt, model, and adapter identities. Replay
verifies these bindings against the input schema, and the episode exporter and
trainer reject mismatched distributions. Legacy receipts without a version
default to `independent/v1` and keep their original seeded draws.

The policy-gradient loss differentiates the normalized joint distribution
(including the derivative of `log Z`), and the KL term uses the same factors
with the existing numerical reference floor. Before updating, the initial
adapter must reproduce both the raw probabilities and the recorded constrained
action log probabilities.

This follows established action-masking practice so the sampling and
policy-gradient distributions match (see
[Huang and Ontañón's analysis](https://arxiv.org/html/2006.14171v3)).

## Effect on proposal rates

Conditioning removes invalid route/question combinations and redistributes
their probability mass across valid choices, including expert requests, which
can increase proposal frequency. Host admission and worker-help controls
continue to apply unchanged. Compare model arms under the same decoding
contract and evaluate scientific outcomes, healthy-episode false alerts, and
general-decision retention separately.
