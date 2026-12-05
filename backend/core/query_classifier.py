import json
import os
import random
from pathlib import Path
from typing import Any, Optional

import torch

from backend.config import get_settings
from backend.core.logger import get_logger
backend_path = os.path.dirname(os.path.dirname(__file__))

logger = get_logger(__name__)

LABEL2ID = {"general": 0, "specialized": 1}
ID2LABEL  = {0: "general",  1: "specialized"}

# general 侧置信度阈值设为 0.85（偏高）：
# 专业问题被误判为通用问题的代价更高——LLM 会用自身知识回答，
# 可能与保单条款矛盾。宁可多走一次 RAG，不要漏掉条款相关问题。
GENERAL_CONFIDENCE_THRESHOLD = 0.85

class QueryClassifier:
    """
    QA Query 二分类器：general / specialized。

    训练阶段：
        qc = QueryClassifier()
        qc.train("backend/core/data/training_data.jsonl", output_dir="models/classifier")

    推理阶段：
        qc = QueryClassifier("models/classifier")
        label, conf = qc.classify("什么是近因原则？")
    """

    _instance: Optional["QueryClassifier"] = None
    def __init__(self, model_path: Optional[str] = None):
        """
        Args:
            model_path:
                - 传入路径 → 加载该路径的模型（可用于加载基座或任意微调模型）
                - None（默认）→ 加载训练好的微调模型（FINETUNED_CLASSIFIER_PATH）
        """
        settings = get_settings()

        if model_path:
            # 显式传入：用于训练时加载基座，或临时切换其他模型
            model_id = model_path
            self._is_finetuned = False if model_path == os.path.join(backend_path, settings.classifier_model_path) else True
        else:
            # 默认：加载微调模型（假设已训练完成）
            model_id = os.path.join(backend_path, settings.finetuned_classifier_path)
            self._is_finetuned = True
        device = 0 if torch.cuda.is_available() else -1
        from transformers import pipeline as hf_pipeline
        self._pipeline = hf_pipeline(task="text-classification",
                                     model=model_id,
                                     device=device,
                                     top_k=None,
                                     truncation=True,
                                     max_length=128,)
        logger.info("query_classifier.loaded", model_id=model_id, finetuned=self._is_finetuned)

    @classmethod
    def get_instance(cls) -> "QueryClassifier":
        """获取单例（首次调用时懒加载）"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def train(
            self,
            data_path: str,
            output_dir: str,
            epochs: int = 8,
            batch_size: int = 64,
            lr: float = 2e-5,
            max_length: int = 128,
            val_ratio: float = 0.1,
            test_ratio: float = 0.1,
            seed: int = 42,
    ) -> None:
        """
        微调当前加载的基座模型，训练完自动保存到 output_dir。

        Args:
            data_path:  训练数据路径（JSONL，每行 {"text": ..., "label": "general/specialized"}）
            output_dir: 微调模型保存目录（训练完可直接用此路径初始化新实例）
            epochs:     训练轮数（默认 8）
            batch_size: 训练批大小（默认 64）
            lr:         学习率（默认 2e-5）
            max_length: Token 最大长度（默认 128，Query 分类用不到长文本）
            val_ratio:  验证集比例（默认 0.1）
            test_ratio: 测试集比例（默认 0.1）
            seed:       随机种子（默认 42）
        """
        # 训练库仅在此方法内 import，推理路径不加载这些依赖
        import numpy as np
        from datasets import Dataset
        from sklearn.metrics import accuracy_score, precision_recall_fscore_support
        from transformers import (
            AutoModelForSequenceClassification,
            AutoTokenizer,
            DataCollatorWithPadding,
            EarlyStoppingCallback,
            Trainer,
            TrainingArguments,
            set_seed,
        )

        set_seed(seed)

        rows = self._load_jsonl(data_path)

        train_rows, val_rows, test_rows = self._stratified_split(
            rows, val_ratio=val_ratio, test_ratio=test_ratio, seed=seed
        )
        logger.info("query_classifier.split",
                    train=len(train_rows), val=len(val_rows), test=len(test_rows))

        # 从当前 pipeline 取 model_id，保持一致
        model_id = self._pipeline.model.config._name_or_path
        tokenizer = AutoTokenizer.from_pretrained(model_id, use_fast=True)
        model = AutoModelForSequenceClassification.from_pretrained(
            model_id,
            num_labels=2,
            label2id=LABEL2ID,
            id2label=ID2LABEL,
            ignore_mismatched_sizes=True,   # 分类头从2类随机初始化
        )
        def to_dataset(rows_: list[dict]) -> Dataset:
            return Dataset.from_dict({
                "text":  [r["text"]              for r in rows_],
                "label": [LABEL2ID[r["label"]]   for r in rows_],
            })

        def tokenize(batch):
            return tokenizer(batch["text"], truncation=True, max_length=max_length)

        train_ds = to_dataset(train_rows).map(tokenize, batched=True,remove_columns=["text"])
        val_ds   = to_dataset(val_rows).map(tokenize,   batched=True, remove_columns=["text"])
        test_ds  = to_dataset(test_rows).map(tokenize,  batched=True, remove_columns=["text"])


        def compute_metrics(eval_pred):
            logits, labels = eval_pred
            preds = np.argmax(logits, axis=-1)
            acc = accuracy_score(labels, preds)
            _, _, f1, _ = precision_recall_fscore_support(
                labels, preds, average="macro", zero_division=0
            )
            return {"accuracy": float(acc), "f1_macro": float(f1)}

        use_cuda = torch.cuda.is_available()
        checkpoint_dir = str(Path(output_dir) / "_checkpoints")

        train_args = TrainingArguments(
            output_dir=checkpoint_dir,
            eval_strategy="epoch",
            save_strategy="epoch",
            load_best_model_at_end=True,     # 训练结束自动加载最优 checkpoint
            metric_for_best_model="f1_macro",
            greater_is_better=True,
            num_train_epochs=epochs,
            per_device_train_batch_size=batch_size,
            per_device_eval_batch_size=batch_size * 2,
            learning_rate=lr,
            warmup_ratio=0.1,
            weight_decay=0.01,
            save_total_limit=1,
            logging_steps=20,
            fp16=use_cuda,
            report_to="none",
            seed=seed,
        )

        trainer = Trainer(
            model=model,
            args=train_args,
            train_dataset=train_ds,
            eval_dataset=val_ds,
            data_collator=DataCollatorWithPadding(tokenizer),# 按照一个批次中最长样本补齐
            compute_metrics=compute_metrics,
            callbacks=[EarlyStoppingCallback(early_stopping_patience=2)],
        )
        trainer.train()
        test_metrics = trainer.evaluate(test_ds)
        logger.info("query_classifier.test_metrics", **{
            k: round(v, 4) for k, v in test_metrics.items() if k.startswith("eval_")
        })

        Path(output_dir).mkdir(parents=True, exist_ok=True)
        trainer.save_model(output_dir)
        tokenizer.save_pretrained(output_dir)
        logger.info("query_classifier.saved", output_dir=output_dir)
        print(f"\n✅ 微调完成，模型保存到：{output_dir}")
        print(f"   下次使用：QueryClassifier('{output_dir}')")

    @staticmethod
    def _load_jsonl(path: str) -> list[dict]:
        rows: list[dict] = []
        with open(path, "r", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):

                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)

                text  = (obj.get("text") or "").strip()
                label = obj.get("label")
                if not text:
                    raise ValueError(f"第 {line_no} 行 text 为空")
                if label not in LABEL2ID:
                    raise ValueError(f"第 {line_no} 行 label 非法: {label!r}")
                rows.append({"text": text, "label": label})
        if not rows:
            raise ValueError(f"训练数据为空：{path}")
        return rows

    @staticmethod
    def _stratified_split(
            rows: list[dict],  # 原始数据列表，每个元素是 {"text": ..., "label": "general"/"specialized"}
            val_ratio: float,  # 验证集比例（如 0.1）
            test_ratio: float,  # 测试集比例（如 0.1）
            seed: int,  # 随机种子，保证可复现
    ) -> tuple[list[dict], list[dict], list[dict]]:  # 返回 (训练集, 验证集, 测试集)
        """按标签做分层切分，保证训练/验证/测试集的类别比例一致。"""
        random.seed(seed)
        buckets: dict[str, list[dict]] = {}
        for row in rows:
            buckets.setdefault(row["label"], []).append(row)
        train_rows, val_rows, test_rows = [], [], []
        for label, group in buckets.items():
            random.shuffle(group)
            n = len(group)
            # 每个类别至少取 1 条，防止小样本切出空集
            n_test = max(1, int(n * test_ratio))
            n_val = max(1, int(n * val_ratio))
            test_rows.extend(group[:n_test])
            val_rows.extend(group[n_test:n_test + n_val])
            train_rows.extend(group[n_test + n_val:])
        random.shuffle(train_rows)

        return train_rows, val_rows, test_rows

    def classify(self, text: str) -> tuple[str, float]:
        """
        对 query 做 general / specialized 二分类。

        Returns:
            (label, confidence)
            label:      "general" 或 "specialized"
            confidence: 对应标签的置信度 [0, 1]

        分类规则：
            P(general) >= 0.85 → ("general",      P(general))
            其余               → ("specialized",  1 - P(general))

        兜底：标签名不匹配时保守返回 ("specialized", 0.5)。
        """
        raw_outputs: list[dict] = self._pipeline(text)[0]

        # 查找 general 标签的分数（兼容大小写和 LABEL_0 格式）
        general_score: Optional[float] = None
        for item in raw_outputs:
            lbl = item["label"].lower()
            if lbl in ("general", "label_0"):
                general_score = item["score"]
                break

        if general_score is None:
            logger.warning("query_classifier.unexpected_labels",
                           labels=[x["label"] for x in raw_outputs])
            return "specialized", 0.5

        if general_score >= GENERAL_CONFIDENCE_THRESHOLD:
            label, confidence = "general", general_score
        else:
            label, confidence = "specialized", 1.0 - general_score

        logger.info("query_classifier.result",
                    text_preview=text[:50],
                    label=label,
                    confidence=round(confidence, 4))
        return label, confidence


_classifier: Optional[QueryClassifier] = None


def get_query_classifier() -> QueryClassifier:
    """获取 QueryClassifier 单例"""
    global _classifier
    if _classifier is None:
        _classifier = QueryClassifier.get_instance()
    return _classifier
if __name__ == '__main__':
    qc = get_query_classifier()
    print(qc.classify(text="本保单的免赔额是多少"))
