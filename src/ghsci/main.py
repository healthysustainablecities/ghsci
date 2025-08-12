from ghsci.settings import settings


def main():
    # Ensure required directories exist at startup
    settings.user.ensure_directories()

if __name__ == "__main__":
    main()



