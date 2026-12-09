"""InfinityPay AI: a read-only assistant for merchants and Super Admins.

See docs/INFINITY_AI.md. The security boundary lives in this package, not
in the prompt and not in the UI:

* tools.py: the only things the model can do. Every tool is read-only,
  takes no merchant id, and is offered per scope (merchant / super_admin).
* readonly.py: tools get a client that can only SELECT.
* security.py: refusals decided before the model is called, phone numbers
  swapped for placeholders before anything leaves, output scrubbed after.
* assistant.py: the bounded tool loop.
"""
