# Draft `option_conflicts`

- **Status:** `draft` (human review required before acceptance)
- **Area:** `option conflicts and mutually exclusive options`
- **Alternative:** None

# Option Conflicts and Mutually Exclusive Options

Support declaring option conflicts so that specified groups of options cannot be provided simultaneously on the command line.

## Requirements

Follow every numbered rule below strictly:

1. **Mutually Exclusive Options via conflicts_with**
   - Option constructor accepts a conflicts_with parameter which takes a collection of option names or Option objects.
   - Providing conflicting options together on the command line raises a BadParameter or UsageError indicating the conflict.
