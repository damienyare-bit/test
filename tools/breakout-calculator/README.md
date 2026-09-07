# Breakout Desk

A Bayesian calculator for the probability that a recording artist becomes a
breakout success in the UK. Single self-contained HTML file — open
`index.html` in a browser, no build step, no dependencies.

## The model

    posterior odds = prior odds × compress( λ · Σ log LR )

- **Prior.** A base rate for the reference class the artist belongs to
  (unsigned / indie debut / major priority / already charted), adjustable
  from 0.1% to 50%.
- **Evidence.** 25 factors across five buses — team & runway, demand
  signals, live trajectory, gatekeepers, artist & catalogue. Each is set to
  yes / unknown / no. Yes contributes its likelihood ratio LR+; unknown
  contributes 1.
- **Absence weight.** LR− is derived, not guessed twice:
  `LR− = (1 − LR+·q) / (1 − q)`, where `q` is the factor's prevalence among
  the non-breakouts in the class. Both LR+ and `q` are editable per factor.
- **Overlap discount (λ).** Radio, editorial, press and agent interest are
  correlated; λ shrinks the summed evidence before it meets the prior.
- **Evidence ceiling (C).** `C·tanh(Σ/C)` stops a long list of ticked boxes
  from reaching certainty. The compressed total is allocated back across the
  factors so the waterfall sums to the posterior.

Evidence is reported in decibans (`10·log₁₀ LR`), so contributions add:
+10 dB is a tenfold shift in the odds, +3 dB is roughly a doubling.

## Notes

The LR+ defaults are judgement priors, not fitted estimates. They are meant
to be argued with and revised against outcomes — the base rate especially:
set it wrong and everything downstream is wrong with it. Working state
(factor settings, weights, prior, definition) persists in the browser's
local storage.
