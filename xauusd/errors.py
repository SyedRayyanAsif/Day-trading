class DataError(Exception):
    """Bad, missing or unusable market data."""


class ConfigError(Exception):
    """A configuration value is missing or not verified well enough."""
