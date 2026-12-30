-- NextPick Authoritative Inventory & Order Fulfillment Schema (MySQL 8.0)
-- Designed for Redis Lua Pre-Deduction + Kafka Async Persistence + Optimistic Locking

CREATE DATABASE IF NOT EXISTS nextpick DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE nextpick;

CREATE TABLE IF NOT EXISTS shop_inventory (
    shop_id     VARCHAR(64) NOT NULL,
    sku_id      VARCHAR(96) NOT NULL,
    stock       INT NOT NULL DEFAULT 0,
    version     INT NOT NULL DEFAULT 0,
    updated_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (shop_id, sku_id),
    INDEX idx_sku (sku_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS orders (
    order_id        VARCHAR(64) PRIMARY KEY,
    user_id         VARCHAR(64) NOT NULL,
    total_amount    DECIMAL(10, 2) NOT NULL,
    currency        VARCHAR(8) NOT NULL DEFAULT 'CNY',
    status          VARCHAR(32) NOT NULL DEFAULT 'PENDING_SYNC',
    deduct_source   VARCHAR(32) NOT NULL DEFAULT 'redis_lua',
    created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_user_created (user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS order_items (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    order_id    VARCHAR(64) NOT NULL,
    shop_id     VARCHAR(64) NOT NULL,
    shop_name   VARCHAR(128) NOT NULL,
    sku_id      VARCHAR(96) NOT NULL,
    sku_name    VARCHAR(255) NOT NULL,
    unit_price  DECIMAL(10, 2) NOT NULL,
    quantity    INT NOT NULL,
    INDEX idx_order (order_id),
    CONSTRAINT fk_order_items_order FOREIGN KEY (order_id) REFERENCES orders(order_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Consumer-side idempotency guard for Kafka at-least-once delivery
CREATE TABLE IF NOT EXISTS mq_consumed_log (
    message_id  VARCHAR(96) PRIMARY KEY,
    topic       VARCHAR(96) NOT NULL,
    order_id    VARCHAR(64) NOT NULL,
    status      VARCHAR(32) NOT NULL,
    consumed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_topic_order (topic, order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
