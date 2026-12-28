package org.lsposed.lsprivilege.shizuku

import org.junit.Assert.assertEquals
import org.junit.Test
import org.lsposed.lsprivilege.data.DirtyWrapArtifactException
import java.io.IOException

class LSPrivilegeUserServiceExitContractTest {
    @Test
    fun `artifact staging failures exit clean skip while other errors stay 1`() {
        assertEquals(6, LSPrivilegeUserService.CleanSkipExitCode)
        assertEquals(
            6,
            LSPrivilegeUserService.failureExitCode(
                DirtyWrapArtifactException("missing DirtyWrap asset"),
            ),
        )
        assertEquals(1, LSPrivilegeUserService.failureExitCode(IOException("other error")))
        assertEquals(
            1,
            LSPrivilegeUserService.failureExitCode(IllegalStateException("other error")),
        )
    }
}
