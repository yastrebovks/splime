#!/usr/bin/env python3
"""Core transport must keep categorical strings stable across pandas 2/3."""

import pandas as pd
from spl.adapters import DATAFRAME_JSON_SPLIT, DATAFRAME_CSV_SEMICOLON, DATAFRAME_XLSX
from cluster_support import Services
from support import main

YAML = """- !DFunction
  name: cat_encoding
  inputs:
  - name: df
    type: pd.DataFrame
  outputs:
  - name: default
    type: pd.DataFrame
  body: |-
    return pd.get_dummies(df, columns=list(df.loc[:, df.dtypes == object].columns), dummy_na=True, sparse=False)
- !DImport
  module: pandas
  alias: pd
"""


def check():
    with Services() as cluster:
        author = cluster.local("author")
        author.publish_yaml(YAML, name="categorical_encoding", entrypoint="cat_encoding")
        frame = pd.DataFrame({"category": ["a", "b", "a"], "value": [1, 2, 3]})
        for adapter in (DATAFRAME_JSON_SPLIT, DATAFRAME_CSV_SEMICOLON, DATAFRAME_XLSX):
            output = author.call(
                "categorical_encoding",
                kwargs={"df": frame},
                adapters={"inputs": {"df": adapter}, "outputs": {"default": DATAFRAME_JSON_SPLIT}},
                timeout_seconds=30,
                progress=False,
            ).output
            assert output.shape == (3, 4), (pd.__version__, adapter, output.shape)
            assert output["category_a"].tolist() == [True, False, True]
            assert output["category_b"].tolist() == [False, True, False]


if __name__ == "__main__":
    main("9 DataFrame", check)
