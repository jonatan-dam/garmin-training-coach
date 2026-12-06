"""The strength planner (M15): a generic engine for autoregulated lifting programs.

The method's values, decision tables and texts are read from a rules file and tables kept in
the data folder (`TrainingData\\strength\\`), never from the repository (D98). The code here only
knows generic mechanisms: tiers, a rated top set (the "RM") with three effort letters, follow-up
sets sized from it, stops, caps, rest, grades, next steps and phases. The tests use a made-up
rules file whose values were chosen not to be anyone's real program.
"""
