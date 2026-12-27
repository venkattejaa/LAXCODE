# Security

## Report a problem

Please [open an issue](https://github.com/venkattejaa/LAXCODE/issues/new) that says only that you found a security
problem, **without the details**. We will then arrange a private way to talk. Never put an API key in an issue.

Fixes go into the newest version, so please check that the problem is still there in it.

## What counts

LAXCODE lets an AI model work in your project, so anything the model reads could try to mislead it. These
must hold even then, and a way around any of them is a security problem:

- Nothing changes, no command runs and no key file is read without your yes to exactly that step.
- The question shows what will really happen. Nothing in it is hidden or shortened without saying so.
- File tools stay inside the folder you started LAXCODE in.
- LAXCODE sends your API key only to its own provider, and doesn't show it or save it in a conversation.

## What does not

- Harm from a step you allowed, or from `--yes`, which allows every step. LAXCODE is not a sandbox: a command
  you allow runs with all your rights.
- A dangerous command that is not on the list of refused ones. The list is a safety net, and the question is
  the protection. Suggestions for it are welcome as ordinary issues.
- Someone who can already use your account on the computer. Keys are plain text files there.
- Wrong or badly written code from a model. Read a change before you allow it.
