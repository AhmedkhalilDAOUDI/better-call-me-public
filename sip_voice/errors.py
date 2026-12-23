"""Errors whose fixed, secret-free message is safe to print to the user."""


class Shown(ValueError):
    """Raise only with a literal message; main() prints it as-is."""
