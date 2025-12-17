"""Parameter validation utility for indicator parameters."""

import logging
import re
from typing import Any, Dict, Optional

from ghsci.api.exceptions import ValidationError
from ghsci.api.models import ParameterSchema

logger = logging.getLogger(__name__)


class ParameterValidator:
    """Validate request parameters against indicator schema."""

    @staticmethod
    def validate_and_fill(
        request_params: Dict[str, Any],
        schema_params: Dict[str, ParameterSchema],
    ) -> Dict[str, Any]:
        """
        Validate and fill in parameters.

        Rules:
        - Required (no default): Must be in request_params. Error if missing.
        - Required (with default): Use default if missing.
        - Optional: Use provided value or default, or skip.
        - Type validation: Validate against schema type constraints.
        - Constraint validation: Validate min, max, enum, pattern.

        Args:
            request_params: Parameters from the request.
            schema_params: Parameter schemas from the indicator definition.

        Returns:
            Validated and filled parameters dict.

        Raises:
            ValidationError: If validation fails.
        """
        validated = {}

        for param_name, schema in schema_params.items():
            # Determine if parameter should be included
            if param_name in request_params:
                value = request_params[param_name]
            elif schema.required:
                # Required parameter - must have default or error
                if schema.default is not None:
                    value = schema.default
                else:
                    raise ValidationError(
                        f"Required parameter '{param_name}' missing with no default"
                    )
            else:
                # Optional parameter - use default if provided
                if schema.default is not None:
                    value = schema.default
                else:
                    # Skip optional parameters with no value and no default
                    continue

            # Validate type and constraints
            ParameterValidator._validate_type(value, schema, param_name)
            ParameterValidator._validate_constraints(value, schema, param_name)

            validated[param_name] = value

        return validated

    @staticmethod
    def _validate_type(value: Any, schema: ParameterSchema, param_name: str) -> None:
        """Validate value matches schema type, including nested structures."""
        if schema.type == "string" and not isinstance(value, str):
            raise ValidationError(
                f"Parameter '{param_name}' must be string, got {type(value).__name__}"
            )
        elif schema.type == "number" and not isinstance(value, (int, float)):
            raise ValidationError(
                f"Parameter '{param_name}' must be number, got {type(value).__name__}"
            )
        elif schema.type == "integer" and not isinstance(value, int):
            raise ValidationError(
                f"Parameter '{param_name}' must be integer, got {type(value).__name__}"
            )
        elif schema.type == "boolean" and not isinstance(value, bool):
            raise ValidationError(
                f"Parameter '{param_name}' must be boolean, got {type(value).__name__}"
            )
        elif schema.type == "array":
            if not isinstance(value, list):
                raise ValidationError(
                    f"Parameter '{param_name}' must be array, got {type(value).__name__}"
                )
            # Deep validation: validate each element if item schema provided
            if schema.items:
                for i, item in enumerate(value):
                    try:
                        # Try to create a ParameterSchema from items dict if it's a dict
                        if isinstance(schema.items, dict):
                            item_schema = ParameterSchema(**schema.items)
                        else:
                            # Assume it's already a ParameterSchema (though unlikely)
                            item_schema = schema.items
                        ParameterValidator._validate_type(
                            item, item_schema, f"{param_name}[{i}]"
                        )
                        ParameterValidator._validate_constraints(
                            item, item_schema, f"{param_name}[{i}]"
                        )
                    except (ValidationError, TypeError, AttributeError) as e:
                        if isinstance(e, ValidationError):
                            raise
                        # If items is not a valid schema structure, skip deep validation
                        logger.debug(
                            f"Cannot validate array items for '{param_name}': {e}"
                        )
        elif schema.type == "object":
            if not isinstance(value, dict):
                raise ValidationError(
                    f"Parameter '{param_name}' must be object, got {type(value).__name__}"
                )
            # Deep validation for object properties would require properties schema
            # This is a simplified version - full JSON Schema properties validation
            # would be more complex and is out of scope for this remediation

    @staticmethod
    def _validate_constraints(
        value: Any, schema: ParameterSchema, param_name: str
    ) -> None:
        """Validate value against constraints (min, max, enum, pattern)."""
        # Enum validation
        if schema.enum is not None and value not in schema.enum:
            raise ValidationError(
                f"Parameter '{param_name}' must be one of {schema.enum}, got {value}"
            )

        # Numeric constraints
        if schema.type in ("number", "integer"):
            if schema.minimum is not None and value < schema.minimum:
                raise ValidationError(
                    f"Parameter '{param_name}' must be >= {schema.minimum}, got {value}"
                )
            if schema.maximum is not None and value > schema.maximum:
                raise ValidationError(
                    f"Parameter '{param_name}' must be <= {schema.maximum}, got {value}"
                )

        # String pattern validation
        if schema.type == "string" and schema.pattern:
            if not re.match(schema.pattern, value):
                raise ValidationError(
                    f"Parameter '{param_name}' does not match pattern {schema.pattern}"
                )

        # Array constraints
        if schema.type == "array" and isinstance(value, list):
            if schema.minItems is not None and len(value) < schema.minItems:
                raise ValidationError(
                    f"Parameter '{param_name}' must have at least {schema.minItems} items, got {len(value)}"
                )
            if schema.maxItems is not None and len(value) > schema.maxItems:
                raise ValidationError(
                    f"Parameter '{param_name}' must have at most {schema.maxItems} items, got {len(value)}"
                )

        # CRS validation for processing_crs parameter
        if param_name == "processing_crs" and schema.type == "string":
            ParameterValidator._validate_crs(value)

    @staticmethod
    def _validate_crs(crs_value: str) -> None:
        """
        Validate CRS code using two-step validation (format + existence).

        Matches pattern from ProjectRegion.validate_crs().
        """
        from pyproj import CRS

        # Step 1: Format validation (regex pattern from ProjectRegion)
        cleaned = crs_value.strip()
        if not cleaned:
            raise ValidationError("CRS cannot be empty")
        if not re.fullmatch(r"[A-Za-z0-9:_.\-/]+", cleaned):
            raise ValidationError(f"Invalid CRS format: {cleaned}")

        # Step 2: Existence validation (pyproj)
        try:
            CRS.from_string(cleaned)
        except Exception as e:
            raise ValidationError(f"Invalid CRS code: {cleaned}. {str(e)}")
