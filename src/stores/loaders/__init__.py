# File loaders: each extracts one family of file types into Sections that
# keep their page / slide / sheet / chapter / timestamp, so chunks can cite
# where they came from. Optional parsers live in pip extras (ocr, audio,
# parquet, outlook); see LoaderFactory.supported_file_types().
