---
name: plan-to-todo
description: Turn a goal, plan or request into a shared Agent Todo list. Use when the user asks to make a todo list, task list or plan to track, to break a goal into tasks, or to start tracking a multi-step piece of work that others (agents or people) will help with.
---

# Turning a goal into an Agent Todo list

A good list lets someone who joins later (another agent, or a person on the team) see at a
glance what the goal is, what is left, who is on what, and what is stuck.

## Steps

1. **Pin down the goal.** One line for the title: the outcome, not the activity
   ("Customer portal v2 live with SSO", not "Work on the portal"). Put context,
   constraints and links in the description.
2. **Check for an existing list** with `todo_find_lists` so you don't start a duplicate.
3. **Draft the tasks**, then create the list in one call with `todo_create_list`:
   - Each task is one concrete outcome that one owner can finish and someone can check.
     Start with a verb: "Decide…", "Draft…", "Fix…", "Confirm…".
   - Aim for 5–25 tasks. Split anything that would take more than a day or needs two
     owners. Don't list trivial steps.
   - Order tasks roughly in the order they should happen; put decisions and blockers early.
   - Use `area` to group (a workstream, component, or audience), a few areas at most.
   - Set `owner` only when it is known (the user named someone, or it is you). Leave it
     empty otherwise.
   - Use `notes` for the facts a newcomer needs: where things are, what was decided, open
     questions. Keep notes factual and short.
   - Mark tasks that wait on something else as `blocked`, with a note naming what.
4. **Report the id.** Tell the user the list id and its web link, and that they can show it
   beside the chat with `/todo <id>`.
5. **Then follow the `agent-todo` skill** while working: claim, log progress, close tasks.
