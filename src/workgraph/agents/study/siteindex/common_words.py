# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: SIM905  (a word list reads better as text)
"""Words too common in study pages to be a topic (ADR-0115).

A page you mark useful teaches its title words to the goal (``goal.learn``).
"solution", "file" and "guide" are in thousands of pages about anything, so
as topics they made any such page a goal page. The lists are measured, not
picked by hand: stems (``terms.stem``) by the share of pages whose text has
them, over 46,705 read pages of 719 sites on 2026-12-27.

- ``EVERYWHERE``: in at least 20% of the pages. Never what makes a phrase a
  topic: "database file" is refused, "database sharding" is not.
- ``COMMON``: in 5% to 20%, and no preset names the word as a topic of its
  own ("context", "report", but not "kafka"). Never a topic alone.

They are data in the code on purpose. Counted from the live index at run
time, they would move with every page read, and measuring the index would
change the goal again.
"""

from __future__ import annotations

EVERYWHERE = frozenset(
    (
        "acces acros add after ai allow also another answer any api application "
        "approach availabl back based becaus becom been befor between both build "
        "built but call case chang check code common content could creat current "
        "data databas design detail developer different don each end engineer even "
        "every exampl exist experienc featur file find first follow full get give "
        "go handl has have help here high if includ information instead just keep "
        "key know languag larg learn let level like list ll load look make manag "
        "many may mean model multipl must my name need next no not now number often "
        "once one only open order other out over own page performanc point post "
        "practic problem proces process product project provid question re read "
        "real request requir resourc result return right run runn same scal search "
        "second see server servic set shar should show singl so softwar solution "
        "some sourc specific start stat step still stor structur such support "
        "system take task team test than them then ther thes they thing thos thre "
        "through time tool two type understand up updat us used user uses valu "
        "version want was way well whil without work would writ "
    ).split()
)
COMMON = frozenset(
    (
        "agent agentic architectur authentication availability backend balanc base "
        "batch behind binary blog book browser capacity captur career chat clas "
        "clean cloud coding collection communication computer condition consistent "
        "context cost cpu customer delivery deploy development diagram distribut "
        "docs document driven dynamic edit engin evaluat evaluation event exact "
        "execution failur fine fit forward function generat generation graph hash "
        "human id impact index inferenc infrastructur internal interview java job "
        "jobs keys knowledg latency lesson library limit link llms lock log logg "
        "loop lot low machin management manager me memory messag method mock multi "
        "news object offer operat optimization pair pattern per pipelin plan plann "
        "plus principl programm prompt protocol python query queu rate region "
        "report retrieval review round serv skill sql storag story stream study "
        "switch technical tell throughput token tree uniqu url vector view virtual "
        "web window workflow "
    ).split()
)
