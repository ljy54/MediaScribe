import React, { useRef, useState } from 'react'
import { useLocale } from '../contexts/LocaleContext'
import { AppTheme } from '../styles/theme'

const MEDIA_EXTENSIONS = ['.mp3', '.wav', '.m4a', '.aac', '.ogg', '.opus', '.flac', '.webm', '.mp4']
const MEDIA_TYPES = ['audio/*', 'video/mp4', 'video/webm']
const ACCEPTED_MEDIA = [...MEDIA_TYPES, ...MEDIA_EXTENSIONS].join(',')

function isSupportedMedia(file: File): boolean {
	const mime = file.type.toLowerCase()
	const name = file.name.toLowerCase()
	return mime.startsWith('audio/') || MEDIA_TYPES.includes(mime) || MEDIA_EXTENSIONS.some(ext => name.endsWith(ext))
}

interface FileUploadProps {
	selectedFile: File | null
	onFileSelect: (file: File | null) => void
	disabled: boolean
	theme: AppTheme
}

const FileUpload: React.FC<FileUploadProps> = ({ selectedFile, onFileSelect, disabled, theme }) => {
	const { t } = useLocale()
	const fileInputRef = useRef<HTMLInputElement>(null)
	const [isDragging, setIsDragging] = useState(false)

	const selectFile = (file?: File) => {
		if (disabled || !file) return
		if (isSupportedMedia(file)) {
			onFileSelect(file)
		} else {
			alert(t('upload.invalidFile'))
		}
	}

	const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
		selectFile(e.target.files?.[0])
		e.target.value = '' // Allow re-selecting the same file
	}

	const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
		e.preventDefault()
		setIsDragging(false)
		selectFile(e.dataTransfer.files?.[0])
	}

	return (
		<div
			onDragEnter={(e) => {
				e.preventDefault()
				if (!disabled) setIsDragging(true)
			}}
			onDragLeave={(e) => {
				e.preventDefault()
				setIsDragging(false)
			}}
			onDragOver={(e) => e.preventDefault()}
			onDrop={handleDrop}
			onClick={() => !disabled && fileInputRef.current?.click()}
			style={{
				border: `2px dashed ${isDragging ? theme.button.primary : theme.input.border}`,
				borderRadius: '8px',
				padding: '32px',
				textAlign: 'center',
				cursor: disabled ? 'not-allowed' : 'pointer',
				backgroundColor: isDragging ? theme.backgroundSecondary : 'transparent',
				color: theme.text,
				transition: 'all 0.2s ease',
				opacity: disabled ? 0.5 : 1,
			}}>
			<input ref={fileInputRef} type="file" hidden onChange={handleFileChange} accept={ACCEPTED_MEDIA} disabled={disabled} />
			<p style={{ margin: 0, fontWeight: 500, color: theme.text }}>
				{selectedFile ? t('upload.selected', { name: selectedFile.name }) : t('upload.dropPrompt')}
			</p>
			<p style={{ margin: '4px 0 0', fontSize: '14px', color: theme.secondaryText }}>{t('upload.supportedHint')}</p>
		</div>
	)
}

export default FileUpload
