"""RPA onboarding: the connection to the RPA platform, and onboarding through it.

Keeps the platform's address and key, reads the systems it offers and the
profiles they are for, and onboards an account by taking an order, opening
its authorize link in the row's browser, and handing the platform the code the
person copies there. The link and the code are credentials: they are kept
nowhere but in memory, where they are used.
"""
