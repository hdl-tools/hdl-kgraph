-- #170 fixture: an APB completer (slave) in VHDL.
library ieee;
use ieee.std_logic_1164.all;

entity apb_timer is
  port (
    PCLK    : in  std_logic;
    PRESETn : in  std_logic;
    PSEL    : in  std_logic;
    PENABLE : in  std_logic;
    PWRITE  : in  std_logic;
    PADDR   : in  std_logic_vector(11 downto 0);
    PWDATA  : in  std_logic_vector(31 downto 0);
    PRDATA  : out std_logic_vector(31 downto 0);
    PREADY  : out std_logic;
    PSLVERR : out std_logic
  );
end entity apb_timer;

architecture rtl of apb_timer is
begin
  PREADY  <= '1';
  PSLVERR <= '0';
  PRDATA  <= (others => '0');
end architecture rtl;
