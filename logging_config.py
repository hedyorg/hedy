import os
import json
import logging
from datetime import datetime


class JSONFormatter(logging.Formatter):
    """Structured JSON formatter for production logs."""
    
    def format(self, record):
        log_data = {
            'timestamp': datetime.utcnow().isoformat() + 'Z',
            'level': record.levelname,
            'logger': record.name,
            'message': record.getMessage(),
            'module': record.module,
            'function': record.funcName,
            'line': record.lineno,
        }
        
        # Add request context if available
        if hasattr(record, 'request_id'):
            log_data['request_id'] = record.request_id
        if hasattr(record, 'user_id'):
            log_data['user_id'] = record.user_id
        if hasattr(record, 'path'):
            log_data['path'] = record.path
        if hasattr(record, 'method'):
            log_data['method'] = record.method
        
        # Add exception info
        if record.exc_info:
            log_data['exception'] = self.formatException(record.exc_info)
        
        return json.dumps(log_data, ensure_ascii=False)


LOGGING_CONFIG = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '[%(asctime)s] %(filename)s %(funcName)s %(lineno)d <%(levelname)s>: '
                      '%(message)s'
        },
        'json': {
            '()': JSONFormatter,
        },
    },
    'handlers': {
        'default': {
            'level': 'DEBUG' if not os.getenv('NO_DEBUG_MODE') else 'INFO',
            'formatter': 'json' if os.getenv('ENVIRONMENT') == 'production' else 'standard',
            'class': 'logging.StreamHandler',
        },
    },
    'loggers': {
        '': {
            'handlers': ['default'],
            'level': 'DEBUG' if not os.getenv('NO_DEBUG_MODE') else 'INFO',
            'propagate': False
        },
    }
}
