"""シードデータ生成スクリプト

Usage:
    # SQLite
    uv run python scripts/seed.py --db-type sqlite --sqlite-path seed.db --count 100000 --seed 42

    # BigQuery (事前に schemas/bigquery/users.json 等でテーブルを作成しておくこと)
    uv run --extra bigquery python scripts/seed.py \
        --db-type bigquery \
        --bigquery-project <PROJECT_ID> \
        --bigquery-dataset <DATASET> \
        --count 100000 \
        --seed 42
"""
import io
import json
import random
import uuid
from typing import Any

import click
from faker import Faker
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from loadtest_api.models.user import Base


def _import_bigquery() -> Any:
    """google-cloud-bigquery を遅延インポートする。"""
    from google.cloud import bigquery

    return bigquery


def _generate_uuid4(rng: random.Random) -> str:
    """再現可能な UUID4 を生成する。"""
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def generate_users(count: int, seed: int | None = None) -> list[dict[str, str | int]]:
    """Faker を使ってユーザーデータを生成する。

    Args:
        count: 生成するユーザー数
        seed: Faker のシード値（再現性のため）

    Returns:
        ユーザーデータの辞書リスト
    """
    fake = Faker()
    if seed is not None:
        Faker.seed(seed)
        rng = random.Random(seed)
    else:
        rng = random.Random()

    users: list[dict[str, str | int]] = []
    seen_emails: set[str] = set()

    for i in range(count):
        user_id: str = _generate_uuid4(rng)
        name: str = fake.name()
        age: int = fake.random_int(min=18, max=80)

        # email を一意にするためにインデックスを付与
        base_email: str = f"user{i}@{fake.domain_name()}"
        while base_email in seen_emails:
            base_email = f"user{i}_{fake.random_int(min=1000, max=9999)}@{fake.domain_name()}"
        seen_emails.add(base_email)

        users.append({
            "id": user_id,
            "name": name,
            "age": age,
            "email": base_email,
        })

    return users


def _seed_sqlite(sqlite_path: str, count: int, batch_size: int, seed: int | None) -> None:
    """SQLite にシードデータを投入する。"""
    engine = create_engine(f"sqlite:///{sqlite_path}", echo=False)

    # DROP → CREATE
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    click.echo(f"テーブルを作成しました: {sqlite_path}")

    # データ生成
    click.echo(f"ユーザーデータを生成中... (count={count})")
    users = generate_users(count=count, seed=seed)

    # バッチ挿入
    click.echo(f"データを挿入中... (batch_size={batch_size})")
    with Session(engine) as session:
        with click.progressbar(length=count, label="Inserting") as bar:
            for i in range(0, count, batch_size):
                batch = users[i:i + batch_size]
                session.execute(
                    text(
                        "INSERT INTO users (id, name, age, email) "
                        "VALUES (:id, :name, :age, :email)"
                    ),
                    batch,
                )
                session.commit()
                bar.update(len(batch))

    engine.dispose()
    click.echo(f"完了: {count} 件のユーザーデータを投入しました。")


def _seed_bigquery(
    project: str | None,
    dataset: str | None,
    table: str,
    count: int,
    seed: int | None,
    write_disposition: str,
) -> None:
    """BigQuery の既存テーブルに Load Job (NDJSON) でシードデータを投入する。"""
    if not project:
        raise click.ClickException(
            "--bigquery-project (または環境変数 APP_BIGQUERY_PROJECT) を指定してください。"
        )
    if not dataset:
        raise click.ClickException(
            "--bigquery-dataset (または環境変数 APP_BIGQUERY_DATASET) を指定してください。"
        )
    if not table or any("`" in part for part in (project, dataset, table)):
        raise click.ClickException("BigQuery の project / dataset / table の指定が不正です。")

    try:
        bigquery = _import_bigquery()
    except ImportError as exc:
        raise click.ClickException(
            "google-cloud-bigquery がインストールされていません。"
            "'uv run --extra bigquery python scripts/seed.py ...' で実行してください。"
        ) from exc

    table_id = f"{project}.{dataset}.{table}"
    client = bigquery.Client(project=project)

    if count == 0:
        if write_disposition == "truncate":
            click.echo(f"テーブルを空にしています: {table_id}")
            client.query(f"TRUNCATE TABLE `{table_id}`").result()
        click.echo("完了: 0 件（投入スキップ）。")
        return

    click.echo(f"ユーザーデータを生成中... (count={count})")
    users = generate_users(count=count, seed=seed)

    ndjson_bytes = ("\n".join(json.dumps(u, ensure_ascii=False) for u in users) + "\n").encode("utf-8")
    stream = io.BytesIO(ndjson_bytes)

    bq_write_disposition = (
        bigquery.WriteDisposition.WRITE_TRUNCATE
        if write_disposition == "truncate"
        else bigquery.WriteDisposition.WRITE_APPEND
    )
    job_config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        create_disposition=bigquery.CreateDisposition.CREATE_NEVER,
        write_disposition=bq_write_disposition,
    )

    click.echo(f"BigQuery へロード中... ({table_id}, mode={write_disposition})")
    load_job = client.load_table_from_file(stream, table_id, job_config=job_config)
    load_job.result()

    dest_table = client.get_table(table_id)
    click.echo(
        f"完了: {count} 件のユーザーデータを投入しました（現在のテーブル行数: {dest_table.num_rows} 件）。"
    )


@click.command()
@click.option("--db-type", type=click.Choice(["sqlite", "bigquery"]), required=True, help="対象 DB タイプ")
@click.option("--sqlite-path", type=str, default="seed.db", help="SQLite ファイルパス")
@click.option(
    "--bigquery-project",
    type=str,
    default=None,
    envvar="APP_BIGQUERY_PROJECT",
    help="BigQuery の GCP プロジェクト ID",
)
@click.option(
    "--bigquery-dataset",
    type=str,
    default=None,
    envvar="APP_BIGQUERY_DATASET",
    help="BigQuery のデータセット名",
)
@click.option("--bigquery-table", type=str, default="users", help="BigQuery のテーブル名")
@click.option(
    "--write-disposition",
    type=click.Choice(["truncate", "append"]),
    default="truncate",
    help="BigQuery への書き込みモード (truncate: 上書き / append: 追記)",
)
@click.option("--count", type=click.IntRange(min=0), default=100_000, help="生成するレコード数")
@click.option("--batch-size", type=click.IntRange(min=1), default=1000, help="バッチ挿入サイズ (SQLite 用)")
@click.option("--seed", type=int, default=None, help="Faker シード値（再現性のため）")
def cli(
    db_type: str,
    sqlite_path: str,
    bigquery_project: str | None,
    bigquery_dataset: str | None,
    bigquery_table: str,
    write_disposition: str,
    count: int,
    batch_size: int,
    seed: int | None,
) -> None:
    """シードデータを生成して DB に投入するスクリプト。"""
    click.echo(f"DB Type: {db_type}")
    click.echo(f"Count: {count}")

    if db_type == "sqlite":
        _seed_sqlite(sqlite_path, count, batch_size, seed)
    elif db_type == "bigquery":
        _seed_bigquery(
            project=bigquery_project,
            dataset=bigquery_dataset,
            table=bigquery_table,
            count=count,
            seed=seed,
            write_disposition=write_disposition,
        )
    else:
        raise click.ClickException(f"未対応の DB タイプ: {db_type}")


if __name__ == "__main__":
    cli()
