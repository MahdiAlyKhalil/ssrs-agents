/* PURPOSE: proven SQL blocks for All Companies reports (data source {@MAIN_DS} = {@SQL_A} / {@MAIN_DB}).
   {@SNIPPET_TESTED} Copy the block you need; don't re-derive it.

   HOW THE COMPANY PATH WORKS
   {@COMPANY_DB}.dbo.[Company details] has Company, FullPath, ServerName, DBName ({@SNIPPET_ROWS}; Company is space-padded -> RTRIM).
   FullPath is a TABLE-NAME PREFIX with an OPEN bracket:  {@CO_LOCAL} -> [{@CO_LOCAL}     {@CO_LINKED} -> {@LINKED_PREFIX}
   Table name = FullPath + '$<NAV table>]'   e.g. @P_CompanyPath + N'$Value Entry]'
   Companies on {@SQL_B} ({@CO_LINKED_CODES}) go through the linked server: pre-aggregate remotely, keep it sargable.
*/

/* ===== 1. Company dropdown (visible P_Company, single-select, no default) =====
   @P_User = MID(code.username,InStr(code.username,"\")+1,LEN(code.username))   (report <Code> UserName() function)
   Returns Company, [user id]  -> Fields Company, user_id.  Only companies the user has NAV permissions in. */
exec [{@PROC_COMPANIES}] @P_User

/* ===== 2. Company path (hidden P_CompanyPath, default from this dataset, field Code) ===== */
select fullpath as Code, RTRIM(Company) as descr
from {@COMPANY_DB}.dbo.[Company details] with (nolock)
where RTRIM(Company) = @P_Company
  and Company not like '%-TEST%';

/* ===== 3. Location dropdown (P_Location; fields Code, Name = 'Code - Name'; filtered by user permissions) ===== */
exec [{@PROC_LOCATIONS}] @P_CompanyPath, @P_User

/* ===== 4. WHITELIST + dynamic SQL template (every data dataset that touches company tables) ===== */
DECLARE @sql nvarchar(max);
IF @P_CompanyPath IS NULL OR NOT EXISTS (SELECT 1 FROM {@COMPANY_DB}.dbo.[Company details] AS cd WITH (NOLOCK)
        WHERE cd.[FullPath] = @P_CompanyPath COLLATE Latin1_General_BIN AND cd.[Company] NOT LIKE '%-TEST%')
BEGIN
    RAISERROR('Invalid company', 16, 1);
    RETURN;
END
SET @sql = REPLACE(REPLACE(N'
SELECT ... FROM {T1} AS a WITH (NOLOCK) JOIN {T2} AS b WITH (NOLOCK) ON ...
WHERE a.[Posting Date] >= @StartDate AND a.[Posting Date] < DATEADD(DAY, 1, @EndDate)',
        N'{T1}', @P_CompanyPath + N'$Value Entry]'),
        N'{T2}', @P_CompanyPath + N'$Item]');
EXEC sp_executesql @sql, N'@StartDate date, @EndDate date', @StartDate = @StartDate, @EndDate = @EndDate;
/* Rules: values ALWAYS go through sp_executesql parameters, never concatenated. Only the whitelisted path is
   concatenated. Inside N'...' double the quotes (''ICAT''). Testing: the SQL tool refuses EXEC, so test the inner
   SELECT with the prefix filled in by hand for 2 companies (one local e.g. {@CO_LOCAL}, one linked e.g. {@CO_LINKED}). */

/* ===== 5. Fiscal years of the company (FY starts 1 April in these companies) ===== */
DECLARE @sql nvarchar(max);
/* (whitelist block from 4 here) */
SET @sql = REPLACE(N'
SELECT DISTINCT YEAR(ap.[Starting Date]) AS [Fiscal Year]
FROM {AP} AS ap WITH (NOLOCK)
WHERE ap.[New Fiscal Year] = 1
ORDER BY [Fiscal Year];', N'{AP}', @P_CompanyPath + N'$Accounting Period]');
EXEC sp_executesql @sql;

/* ===== 6. Sales from Value Entry (house logic, matches the analyst figures) =====
   [Item Ledger Entry Type] = 1 (Sale); amount = [Sales Amount (Actual)]; qty = -[Invoiced Quantity];
   cost = -[Cost Amount (Actual)];
   OUTPUT: CAST every money/qty/cost/margin/% column to decimal(19,2). NAV is decimal(38,20) and big SUMs overflow
   the report server (OverflowException); SQL and Python tests never show it.
   item category = [Global Dimension 2 Code] (dimension 'ICAT', blank -> '00840');
   ICAT names: {Dimension Value} where [Dimension Code] = 'ICAT'. Pre-aggregate by dimension + day before joining
   when the company is on the linked server ({@PERF_NOTE}). */
