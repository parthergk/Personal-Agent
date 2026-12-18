TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Store a user memory (text, link, image, audio, video, or document) in the database.",
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_type": {
                        "type": "string",
                        "enum": ["text", "link", "image", "audio", "video", "document"],
                        "description": "The classification of the memory."
                    },
                    "content": {
                        "type": "string",
                        "description": "For file types (image, audio, video, document), use the file path. For link type, use the URL. For text type, use the text content."
                    },
                    "metadata": {
                        "type": "object",
                        "description": "Information parsed/generated from the caption, e.g. title, category, and description.",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": "A generated title for the memory based on the caption/description."
                            },
                            "category": {
                                "type": "string",
                                "description": "A generated category name for categorization."
                            },
                            "description": {
                                "type": "string",
                                "description": "A description of the memory."
                            }
                        },
                        "required": ["title", "category", "description"]
                    }
                },
                "required": ["memory_type", "content", "metadata"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "Query stored memories semantically (notes, links, photos, files). Do NOT use this tool for reminders.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The text to search for within memories."
                    },
                    "memory_type": {
                        "type": "string",
                        "enum": ["text", "link", "image", "audio", "video", "document"],
                        "description": "Optional type parameter to restrict the search filter."
                    }
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_reminder",
            "description": "Create a reminder for the user with a specific task and date/time.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The description of the task to be reminded of."
                    },
                    "due_at": {
                        "type": "string",
                        "description": "The date and time when the reminder should trigger, formatted as an ISO 8601 string (YYYY-MM-DDTHH:MM:SS), resolved relative to the current local time."
                    }
                },
                "required": ["message", "due_at"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_reminder",
            "description": "Update or reschedule the time/date of an existing reminder for the user. Searches active reminders internally by task keywords—call this tool directly without searching beforehand.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The description, task name, or keywords identifying the existing reminder to be updated."
                    },
                    "due_at": {
                        "type": "string",
                        "description": "The new/updated date and time when the reminder should trigger, formatted as an ISO 8601 string (YYYY-MM-DDTHH:MM:SS), resolved relative to the current local time."
                    },
                    "original_due_at": {
                        "type": "string",
                        "description": "Optional current scheduled date/time (ISO 8601 YYYY-MM-DDTHH:MM:SS or HH:MM) to disambiguate when multiple reminders share the same task."
                    }
                },
                "required": ["message", "due_at"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_reminder",
            "description": "Cancel or delete an existing pending reminder for the user. Searches active reminders internally by task keywords—call this tool directly without searching beforehand.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The description, task name, or keywords identifying the existing reminder to cancel."
                    },
                    "original_due_at": {
                        "type": "string",
                        "description": "Optional scheduled date/time (ISO 8601 YYYY-MM-DDTHH:MM:SS or HH:MM) to disambiguate when multiple reminders share the same task."
                    }
                },
                "required": ["message"]
            }
        }
    }
]
