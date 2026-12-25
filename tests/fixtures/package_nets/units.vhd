library ieee;
use ieee.std_logic_1164.all;
use work.vpk.all;

entity vhd_writer is
  port (c, d : in std_logic; b : in std_logic_vector(7 downto 0));
end entity;

architecture rtl of vhd_writer is
begin
  process (c) begin
    if rising_edge(c) then
      v <= d;
      work.vpk.w <= b;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity vhd_flop is
  port (c, d : in std_logic; q : out std_logic);
end entity;

architecture one of vhd_flop is
begin
  process (c) begin
    if rising_edge(c) then
      q <= d and work.vpk.K;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
use work.vpk.v;

entity vhd_top is
  port (
    ca, cb, d : in std_logic;
    b : in std_logic_vector(7 downto 0);
    q, p : out std_logic;
    r : out std_logic_vector(7 downto 0)
  );
end entity;

architecture top of vhd_top is
begin
  u_writer : entity work.vhd_writer port map (c => ca, d => d, b => b);
  u_port : entity work.vhd_flop port map (c => cb, d => work.vpk.v, q => p);
  process (cb) begin
    if rising_edge(cb) then
      q <= v;
      r <= work.vpk.w;
    end if;
  end process;
end architecture;
