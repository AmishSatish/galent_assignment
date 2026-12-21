---
name: user-does-commits
description: On the Orvane project the user makes all git commits themselves; never commit or branch for them
metadata:
  type: feedback
---

The user makes all git commits on this project. Leave changes uncommitted in the working tree. Don't create branches or commits, and tell the user when a step is a good point to commit.

**Why:** the brief requires a full commit history, and the user wants to control how it reads.

**How to apply:** this holds for every phase unless the user says otherwise. Related: [[plan-before-build]], [[orvane-project-context]]
