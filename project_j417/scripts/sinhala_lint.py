"""Command-line entry point for the Sinhala output linter."""
from app.services.sinhala_lint import lint, main, print_report


if __name__ == "__main__":
    main()
