"""
合成Agent生成器
当知识图谱中的实体数量不足时，使用LLM生成合成实体以补充Agent数量
"""

import json
import math
import re
import uuid
from typing import Dict, Any, List, Optional, Callable, Set

from openai import OpenAI

from ..config import Config
from ..utils.logger import get_logger
from .zep_entity_reader import EntityNode

logger = get_logger('mirofish.synthetic_agent')

# 每批生成的合成实体数量
SYNTHETIC_BATCH_SIZE = 15


class SyntheticAgentGenerator:
    """
    合成Agent生成器

    使用LLM根据模拟主题和已有实体信息，生成多样化的合成实体，
    确保模拟具有足够数量的参与者。
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None
    ):
        self.api_key = api_key or Config.LLM_API_KEY
        self.base_url = base_url or Config.LLM_BASE_URL
        self.model_name = model_name or Config.LLM_MODEL_NAME

        if not self.api_key:
            raise ValueError("LLM_API_KEY 未配置")

        self.client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url
        )

    def generate_synthetic_entities(
        self,
        count: int,
        simulation_requirement: str,
        document_text: str,
        existing_entities: List[EntityNode],
        progress_callback: Optional[Callable[[int, int, str], None]] = None
    ) -> List[EntityNode]:
        """
        生成合成实体以补充Agent数量

        Args:
            count: 需要生成的合成实体数量
            simulation_requirement: 模拟需求描述
            document_text: 原始文档内容
            existing_entities: 已有的真实实体列表
            progress_callback: 进度回调 (current, total, message)

        Returns:
            List[EntityNode]: 生成的合成实体列表
        """
        logger.info(f"开始生成 {count} 个合成实体")

        # 收集已有实体的类型和名称
        existing_types = self._collect_entity_types(existing_entities)
        existing_names = {e.name for e in existing_entities}

        # 分批生成
        num_batches = math.ceil(count / SYNTHETIC_BATCH_SIZE)
        all_synthetic = []

        for batch_idx in range(num_batches):
            batch_count = min(SYNTHETIC_BATCH_SIZE, count - len(all_synthetic))

            if progress_callback:
                progress_callback(
                    len(all_synthetic), count,
                    f"生成合成Agent ({len(all_synthetic) + 1}-{len(all_synthetic) + batch_count}/{count})..."
                )

            batch = self._generate_batch(
                batch_count=batch_count,
                simulation_requirement=simulation_requirement,
                document_text=document_text,
                existing_types=existing_types,
                existing_names=existing_names,
                already_generated=all_synthetic
            )

            all_synthetic.extend(batch)
            # Track names to avoid duplicates across batches
            for entity in batch:
                existing_names.add(entity.name)

        if progress_callback:
            progress_callback(len(all_synthetic), count, f"合成Agent生成完成，共 {len(all_synthetic)} 个")

        logger.info(f"合成实体生成完成: 请求 {count} 个，实际生成 {len(all_synthetic)} 个")
        return all_synthetic

    def _collect_entity_types(self, entities: List[EntityNode]) -> Set[str]:
        """收集已有实体的类型"""
        types = set()
        for entity in entities:
            entity_type = entity.get_entity_type()
            if entity_type:
                types.add(entity_type)
        return types

    def _generate_batch(
        self,
        batch_count: int,
        simulation_requirement: str,
        document_text: str,
        existing_types: Set[str],
        existing_names: Set[str],
        already_generated: List[EntityNode]
    ) -> List[EntityNode]:
        """生成一批合成实体"""

        prompt = self._build_prompt(
            batch_count=batch_count,
            simulation_requirement=simulation_requirement,
            document_text=document_text,
            existing_types=existing_types,
            existing_names=existing_names,
            already_generated=already_generated
        )

        try:
            response = self.client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是社交媒体舆论模拟专家。根据模拟主题生成多样化、真实的虚拟人物。"
                            "必须返回有效的JSON数组格式。使用中文。"
                        )
                    },
                    {"role": "user", "content": prompt}
                ],
                temperature=0.9,
                max_tokens=4000
            )

            content = response.choices[0].message.content
            return self._parse_response(content, batch_count, existing_names)

        except Exception as e:
            logger.error(f"LLM生成合成实体失败: {e}")
            # 降级为规则生成
            return self._generate_by_rule(batch_count, existing_types, existing_names)

    def _build_prompt(
        self,
        batch_count: int,
        simulation_requirement: str,
        document_text: str,
        existing_types: Set[str],
        existing_names: Set[str],
        already_generated: List[EntityNode]
    ) -> str:
        """构建LLM提示词"""

        # 截断文档
        doc_preview = document_text[:3000] if document_text else "无"

        # 已有实体名称
        existing_list = ", ".join(list(existing_names)[:30]) if existing_names else "无"

        # 已有类型
        type_list = ", ".join(existing_types) if existing_types else "Student, Expert, MediaWorker, PublicFigure"

        # 已生成的合成实体名称（避免重复）
        generated_names = ", ".join(e.name for e in already_generated[:30]) if already_generated else "无"

        return f"""根据以下模拟主题，生成 {batch_count} 个多样化的虚拟社交媒体用户。

## 模拟主题
{simulation_requirement}

## 背景资料（节选）
{doc_preview}

## 已有的真实实体
{existing_list}

## 已生成的合成实体
{generated_names}

## 要求

1. 生成 {batch_count} 个与主题相关的虚拟人物
2. 确保多样性：不同年龄段、职业、立场（支持/反对/中立/旁观）、活跃度
3. 名称不要与已有实体或已生成的合成实体重复
4. 可用的实体类型: {type_list}, Student, Expert, MediaWorker, PublicFigure, Citizen, Professional
5. 每个人物的summary应包含：身份背景、与主题的关系、可能的立场和行为倾向

## 返回格式

返回JSON数组，每个元素包含:
```json
[
  {{
    "name": "人物姓名",
    "entity_type": "实体类型",
    "summary": "详细的人物描述（100-200字）"
  }}
]
```

请直接返回JSON数组，不要添加其他文字。"""

    def _parse_response(
        self,
        content: str,
        expected_count: int,
        existing_names: Set[str]
    ) -> List[EntityNode]:
        """解析LLM返回的JSON，生成EntityNode列表"""

        # 提取JSON内容
        content = content.strip()

        # 尝试提取代码块中的JSON
        json_match = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', content, re.DOTALL)
        if json_match:
            content = json_match.group(1).strip()

        # 尝试提取数组
        array_match = re.search(r'\[.*\]', content, re.DOTALL)
        if array_match:
            content = array_match.group(0)

        try:
            items = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"解析合成实体JSON失败: {e}")
            return []

        if not isinstance(items, list):
            logger.error(f"LLM返回的不是数组: {type(items)}")
            return []

        entities = []
        for item in items:
            if not isinstance(item, dict):
                continue

            name = item.get("name", "").strip()
            if not name or name in existing_names:
                continue

            entity_type = item.get("entity_type", "Citizen").strip()
            summary = item.get("summary", "").strip()

            entity = EntityNode(
                uuid=f"synthetic-{uuid.uuid4()}",
                name=name,
                labels=["Entity", entity_type],
                summary=summary or f"{name}是一位与该话题相关的{entity_type}",
                attributes={"synthetic": True}
            )

            entities.append(entity)
            existing_names.add(name)

        logger.info(f"成功解析 {len(entities)}/{expected_count} 个合成实体")
        return entities

    def _generate_by_rule(
        self,
        count: int,
        existing_types: Set[str],
        existing_names: Set[str]
    ) -> List[EntityNode]:
        """规则降级：当LLM失败时使用模板生成"""
        logger.warning(f"使用规则降级生成 {count} 个合成实体")

        templates = [
            ("Student", "一位关注此话题的在校大学生，经常在社交媒体上发表看法"),
            ("Expert", "一位相关领域的专业人士，对此话题有深入了解"),
            ("Citizen", "一位普通市民，从日常生活角度关注此话题"),
            ("MediaWorker", "一位媒体从业者，关注此话题的报道价值"),
            ("PublicFigure", "一位有一定社会影响力的公众人物"),
            ("Professional", "一位相关行业的从业者，从职业角度看待此话题"),
        ]

        entities = []
        for i in range(count):
            template_idx = i % len(templates)
            entity_type, base_summary = templates[template_idx]

            name = f"合成用户{i + 1}"
            # Ensure unique name
            while name in existing_names:
                name = f"合成用户{i + 1}_{uuid.uuid4().hex[:4]}"

            entity = EntityNode(
                uuid=f"synthetic-{uuid.uuid4()}",
                name=name,
                labels=["Entity", entity_type],
                summary=base_summary,
                attributes={"synthetic": True}
            )

            entities.append(entity)
            existing_names.add(name)

        return entities
