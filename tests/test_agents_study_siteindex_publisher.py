"""Posts a product or AI company published on a shared blog platform (medium.com,
dev.to, Substack, Hashnode) are read before posts by one writer."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_publisher as pub
from workgraph.agents.study import siteindex_store as store


def test_company_publications_on_shared_platforms() -> None:
    assert pub.company("https://medium.com/airbnb-engineering/x-1a2b3c4d5e") == (
        "airbnb-engineering"  # named in the company list
    )
    assert pub.company("https://medium.com/netflix-techblog/x-1a2b3c4d") == "netflix"
    assert pub.company("https://medium.com/@openai/gpt-1a2b3c4d") == "openai"
    assert pub.company("https://medium.com/uberengineering/post") == "uber"
    assert pub.company("https://huggingface.substack.com/p/agents") == "huggingface"
    assert pub.company("https://dev.to/mistral-ai/fast-inference") == "mistralai"


def test_writers_and_own_blogs_get_no_bonus() -> None:
    # one writer, a writer whose words include a brand, a site-wide Medium blog
    assert (
        pub.company("https://medium.com/@aalekh.xams/amazon-sde-1-78d1900310dc") == ""
    )
    assert pub.company("https://medium.com/line-of-code/tips-1a2b3c4d") == ""
    assert pub.company("https://netflixtechblog.com/title-launch-8efe69ebd653") == ""
    assert pub.company("https://medium.com/") == ""
    assert pub.bonus("https://example.com/blog/post") == 0.0
    # consulting firms are not product companies
    assert pub.company("https://medium.com/thoughtworks-engineering/x") == ""


def test_company_post_is_queued_before_a_writers_post(tmp_path: Path) -> None:
    sd = gm.from_text("o/sd", "", preset="system-design")
    with store.connect(HubPaths(home=tmp_path), "medium.com") as con:
        fr = frontier.Frontier([sd], lambda u: True)
        company = "https://medium.com/pinterest-engineering/sharding-mysql-1a2b3c4d"
        writer = "https://medium.com/@someone/sharding-mysql-5e6f7a8b"
        assert fr.offer(con, writer, "Sharding MySQL at scale", "link", 1)
        assert fr.offer(con, company, "Sharding MySQL at scale", "link", 1)
        got = dict(con.execute("SELECT url, prio FROM queue").fetchall())
        assert round(got[company] - got[writer], 6) == pub.BONUS
        assert store.pop(con, 1)[0]["url"] == company
