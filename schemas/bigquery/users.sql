-- BigQuery テーブル定義 (users)
-- ORM 定義: src/loadtest_api/models/user.py
--
-- 使用方法:
--   <PROJECT_ID> と <DATASET> を実際の値に置き換えて、
--   BigQuery クエリエディタまたは bq query で実行してください。

CREATE TABLE `<PROJECT_ID>.<DATASET>.users` (
  id    STRING NOT NULL OPTIONS (description = 'UUID v4（小文字・ハイフン区切り、36文字）'),
  name  STRING NOT NULL OPTIONS (description = 'ユーザーのフルネーム（フルスキャン検索ベンチマーク用にインデックスなし）'),
  age   INT64  NOT NULL OPTIONS (description = 'ユーザーの年齢（18〜80）'),
  email STRING NOT NULL OPTIONS (description = 'ユーザーのメールアドレス')
);
