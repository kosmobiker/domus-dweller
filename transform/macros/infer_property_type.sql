{% macro infer_property_type_from_title(title_expr, mode_expr) %}
CASE
    WHEN regexp_matches(
        lower(COALESCE({{ title_expr }}, '')),
        '(?:^|[^a-ząćęłńóśźż])(mieszkani[a-ząćęłńóśźż]*|kawalerk[a-ząćęłńóśźż]*|kawalerce|apartament[a-ząćęłńóśźż]*|garsonier[a-ząćęłńóśźż]*)(?:$|[^a-ząćęłńóśźż])'
    ) THEN 'flat'
    WHEN regexp_matches(
        lower(COALESCE({{ title_expr }}, '')),
        '(?:^|[^a-ząćęłńóśźż])(dom(?:u|em|y|ek|ku|kiem)?|bli[zź]niak[a-ząćęłńóśźż]*|szeregow(?:iec|c[a-ząćęłńóśźż]*|[oó]wk[a-ząćęłńóśźż]*))(?:$|[^a-ząćęłńóśźż])'
    ) THEN 'house'
    WHEN {{ mode_expr }} = 'rent'
     AND regexp_matches(
        lower(COALESCE({{ title_expr }}, '')),
        '(?:^|[^a-ząćęłńóśźż])(pok[oó]j|pokoju|stancj[aąeęi])(?:$|[^a-ząćęłńóśźż])'
    ) THEN 'room'
    ELSE 'unknown'
END
{% endmacro %}
