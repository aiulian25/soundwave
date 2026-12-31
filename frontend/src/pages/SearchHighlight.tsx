import { Box } from '@mui/material';

// Highlight matching text in suggestions
export default function SearchHighlight({ text, query }: { text: string; query: string }) {
  if (!query.trim()) return text;

  const lowerText = text.toLowerCase();
  const lowerQuery = query.toLowerCase();
  const index = lowerText.indexOf(lowerQuery);

  if (index === -1) return text;

  return (
    <>
      {text.slice(0, index)}
      <Box component="span" sx={{ fontWeight: 700, color: 'primary.main' }}>
        {text.slice(index, index + query.length)}
      </Box>
      {text.slice(index + query.length)}
    </>
  );
}
