-- Package names: underscores now separate words ("Garden_Party" is two words, like "Garden Party").
UPDATE memory_items SET key = trim(replace(replace(key, '_', ' '), '  ', ' '));
