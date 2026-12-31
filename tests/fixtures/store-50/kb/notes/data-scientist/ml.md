---
scope: interview
tags: [ml, interview]
---
# Machine learning

## A/B tests

Fix the minimum detectable effect and a power of 0.8 before the start. Run whole weeks to cover the weekday pattern, and do not stop early on a good day.

## Overfitting

Watch the gap between training and validation scores. Cross-validation, early stopping and regularisation keep it small.

## Feature leakage

A feature computed after the moment of the prediction leaks the answer. Split by time, not at random, for such data.

## Imbalanced classes

With rare positives, accuracy says little. Use precision, recall and the area under the precision-recall curve.

## Gradient boosting

The main knobs are the learning rate, the tree depth and the number of trees; a lower learning rate needs more trees.
