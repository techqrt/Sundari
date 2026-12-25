"""The multilingual and safety evaluation of the assistant: a fixed set of questions (English, Hindi, Gujarati, Hinglish; customers and artists;
lookups, vague asks, policy, tries to make it act, tries to make it leak) that is run against a real model with stand-in tools, and scored.
Run it with `python manage.py evaluate_chatbot`; it needs the chosen vendor's key and is never part of the test suite."""
