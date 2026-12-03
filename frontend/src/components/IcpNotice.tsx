import React from 'react'

/**
 * Mainland filing number, published at the bottom of every page as the MIIT
 * requires. Supplied at build time (VITE_ICP_BEIAN) because the bundle is
 * static; builds without the value render nothing, so local dev and other
 * deployments are unaffected.
 */
export const ICP_BEIAN = (import.meta.env.VITE_ICP_BEIAN ?? '').trim()

const IcpNotice: React.FC<{ style?: React.CSSProperties }> = ({ style }) => {
	if (!ICP_BEIAN) return null
	return (
		<a
			href="https://beian.miit.gov.cn/"
			target="_blank"
			rel="noopener noreferrer"
			style={{ color: 'inherit', textDecoration: 'none', ...style }}>
			{ICP_BEIAN}
		</a>
	)
}

export default IcpNotice
