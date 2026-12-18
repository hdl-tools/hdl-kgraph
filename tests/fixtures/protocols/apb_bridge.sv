// #170 fixture: an APB requester (master) with a prefixed port group.
module apb_bridge (
    input  logic        pclk,
    output logic        apb_psel,
    output logic        apb_penable,
    output logic        apb_pwrite,
    output logic [11:0] apb_paddr,
    output logic [31:0] apb_pwdata,
    input  logic [31:0] apb_prdata,
    input  logic        apb_pready
);
endmodule
